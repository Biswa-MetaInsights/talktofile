"""Local PDF extraction plus an opt-in, bounded LlamaParse fallback.

Document bytes and extracted content stay in memory locally. The SQLite ledger
contains only monthly credit reservations; failures are deliberately not refunded
because a timed-out request may already have incurred a provider charge.
"""

import asyncio
import io
import json
import logging
import math
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone

import fitz
import httpx
import pdfplumber

logger = logging.getLogger("talktofile.pdf")
_PDF_GATE = asyncio.Semaphore(2)
_TIERS = {"cost_effective": 3, "agentic": 10, "agentic_plus": 25}


@dataclass
class PDFPage:
    number: int
    text: str = ""
    tables: int = 0
    needs_cloud: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class PDFResult:
    pages: list[PDFPage]

    @property
    def has_tables(self) -> bool:
        return any(p.tables for p in self.pages)

    @property
    def text(self) -> str:
        if not any(p.text.strip() for p in self.pages):
            return ""
        parts = []
        for p in self.pages:
            body = p.text.strip() or "[No readable text recovered from this page.]"
            if p.notes:
                body += "\n[Extraction note: " + " ".join(p.notes) + "]"
            parts.append(f"[Page {p.number}]\n{body}")
        return "\n\n".join(parts)


def _table_markdown(rows: list[list]) -> str:
    width = max((len(row) for row in rows), default=0)
    if width < 2 or len(rows) < 2:
        return ""
    clean = []
    for row in rows:
        cells = [str(c or "").strip().replace("|", "\\|").replace("\n", "<br>") for c in row]
        clean.append(cells + [""] * (width - len(cells)))
    # A paragraph clipped by chart rules is not a two-column table. Require at
    # least two populated columns on two rows before replacing the source text.
    if sum(sum(bool(c) for c in row) >= 2 for row in clean) < 2:
        return ""
    def line(row):
        return "| " + " | ".join(row) + " |"
    return "\n".join([line(clean[0]), line(["---"] * width), *map(line, clean[1:])])


def _ocr_page(page, settings) -> str:
    """Tesseract over stdin/stdout: no temporary document or image files."""
    if not shutil.which("tesseract"):
        return ""
    scale = min(150 / 72, math.sqrt(6_000_000 / max(page.rect.get_area(), 1)))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", settings.pdf_ocr_languages, "--psm", "3"],
            input=pix.tobytes("png"), capture_output=True,
            timeout=settings.pdf_ocr_timeout_seconds,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"}, check=False,
        )
        return result.stdout.decode("utf-8", errors="replace").strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def extract_pdf_locally(content: bytes, settings) -> PDFResult:
    """Recover text per page, preserve ruled tables, OCR meaningful image areas."""
    try:
        document = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise ValueError("This PDF is damaged or could not be opened.") from exc
    with document:
        if document.needs_pass:
            raise ValueError("This PDF is password protected. Upload an unlocked copy.")
        if len(document) > settings.pdf_max_pages:
            raise ValueError(f"This PDF exceeds the {settings.pdf_max_pages}-page processing limit.")
        try:
            plumber = pdfplumber.open(io.BytesIO(content))
        except Exception:
            plumber = None
        pages = []
        ocr_count = 0
        try:
            for idx, page in enumerate(document):
                text = page.get_text("text", sort=True).strip()
                spatial_text = text
                tables = []
                pp = plumber.pages[idx] if plumber and idx < len(plumber.pages) else None
                if pp is not None:
                    try:
                        alternative = (pp.extract_text() or "").strip()
                        if len(alternative) > len(text):
                            text = alternative
                        tables = [t for t in pp.find_tables() if _table_markdown(t.extract())]
                    except Exception:
                        logger.info("Local PDF table extraction unavailable on page %d", idx + 1)
                result = PDFPage(number=idx + 1, text=text, tables=len(tables))
                if tables:
                    # Keep surrounding prose once and replace table bodies with rows.
                    try:
                        boxes = [t.bbox for t in tables]
                        prose = pp.filter(lambda c: not any(
                            b[0] <= (c.get("x0", 0) + c.get("x1", 0)) / 2 <= b[2]
                            and b[1] <= (c.get("top", 0) + c.get("bottom", 0)) / 2 <= b[3]
                            for b in boxes
                        )).extract_text() or ""
                        rendered = ["[Table]\n" + _table_markdown(t.extract()) for t in tables]
                        result.text = "\n\n".join([prose.strip(), *rendered]).strip()
                    except Exception:
                        result.text += "\n\n" + "\n\n".join(_table_markdown(t.extract()) for t in tables)
                image_area = sum(fitz.Rect(info["bbox"]).get_area() for info in page.get_image_info())
                significant_image = image_area / max(page.rect.get_area(), 1) > 0.15
                sparse = len(text.strip()) < 50
                complex_vectors = not tables and len(page.get_drawings()) >= 20
                numeric_rows = sum(
                    len(re.findall(r"(?<!\w)[+-]?\d[\d,.%]*", line)) >= 2 and bool(re.search(r"\s{2,}", line))
                    for line in spatial_text.splitlines()
                )
                borderless_table = not tables and numeric_rows >= 2
                merged_table = any(any(cell is None for row in table.extract() for cell in row) for table in tables)
                result.needs_cloud = significant_image or complex_vectors or borderless_table or merged_table or (sparse and bool(text))
                if borderless_table or merged_table:
                    result.notes.append("Table layout may contain unresolved column or merged-cell relationships.")
                if significant_image:
                    result.notes.append("Image meaning has not been interpreted; OCR only recovers visible text.")
                    if settings.pdf_ocr_enabled and ocr_count < settings.pdf_ocr_max_pages:
                        ocr_count += 1
                        ocr = _ocr_page(page, settings)
                        if sparse and ocr:
                            result.text = ocr
                        elif ocr and len(set(ocr.split()) - set(text.split())) >= 5:
                            result.text += "\n\n[Image text (OCR)]\n" + ocr
                    if not result.text.strip():
                        result.notes.append("OCR did not recover readable text.")
                if complex_vectors:
                    result.notes.append("Complex chart or diagram layout may need advanced parsing.")
                pages.append(result)
        finally:
            if plumber:
                plumber.close()
    return PDFResult(pages)


def reserve_credits(path: str, credits: int, limit: int, month: str | None = None) -> bool:
    """Atomic across threads/processes; survives restarts on a persistent volume."""
    if credits <= 0 or limit <= 0:
        return False
    month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=5) as db:
        db.execute("CREATE TABLE IF NOT EXISTS credits (month TEXT PRIMARY KEY, reserved INTEGER NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT reserved FROM credits WHERE month = ?", (month,)).fetchone()
        used = row[0] if row else 0
        if used + credits > limit:
            return False
        db.execute("INSERT INTO credits VALUES (?, ?) ON CONFLICT(month) DO UPDATE SET reserved = excluded.reserved",
                   (month, used + credits))
    return True


async def parse_cloud_pages(content: bytes, numbers: list[int], settings) -> dict[int, str]:
    """Send only selected pages to the EU endpoint; never retry a billable POST."""
    if not numbers or not settings.llamaparse_enabled or not settings.llama_cloud_api_key.strip():
        return {}
    tier = settings.llamaparse_tier
    if tier not in _TIERS:
        return {}
    if len(numbers) > settings.llamaparse_max_pages_per_file:
        return {}  # never silently enrich just the first few pages
    # Reserve the highest supported tier rate, leaving headroom for pricing drift.
    try:
        allowed = await asyncio.to_thread(
            reserve_credits, settings.llamaparse_budget_db, 25 * len(numbers),
            min(settings.llamaparse_monthly_credit_limit, 9000),
        )
    except (OSError, sqlite3.Error):
        logger.warning("Advanced PDF parsing disabled: credit ledger unavailable")
        return {}
    if not allowed:
        return {}
    with fitz.open(stream=content, filetype="pdf") as original, fitz.open() as selected:
        for number in numbers:
            selected.insert_pdf(original, from_page=number - 1, to_page=number - 1)
        payload = selected.tobytes(garbage=4, deflate=True)
    configuration = {
        "tier": tier, "version": "latest", "disable_cache": True,
        "agentic_options": {"custom_prompt": (
            "Preserve all source text, table headers, row associations, units, dates and numbers exactly. "
            "Describe visible charts and diagrams in words, including their labels and relationships. "
            "Never invent missing values; explicitly mark unreadable content."
        )},
        "output_options": {"images_to_save": [], "markdown": {"tables": {"output_tables_as_markdown": True}}},
        "processing_control": {"timeouts": {"base_in_seconds": settings.llamaparse_timeout_seconds}},
    }
    async def request():
        async with httpx.AsyncClient(
            base_url="https://api.cloud.eu.llamaindex.ai", timeout=30,
            headers={"Authorization": f"Bearer {settings.llama_cloud_api_key.strip()}"},
        ) as client:
            response = await client.post("/api/v2/parse/upload", files={"file": ("pages.pdf", payload, "application/pdf")},
                                         data={"configuration": json.dumps(configuration)})
            response.raise_for_status()
            job_id = response.json()["id"]
            # Only a job identifier returned by the provider may form this path.
            if not isinstance(job_id, str) or not job_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in job_id):
                return {}
            while True:
                response = await client.get(f"/api/v2/parse/{job_id}", params={"expand": "markdown"})
                response.raise_for_status()
                result = response.json()
                status = result.get("job", {}).get("status")
                if status == "COMPLETED":
                    output = {}
                    for page in result.get("markdown", {}).get("pages", []):
                        n = page.get("page_number")
                        if page.get("success") is True and isinstance(n, int) and 1 <= n <= len(numbers):
                            text = page.get("markdown")
                            if isinstance(text, str) and text.strip():
                                output[numbers[n - 1]] = text.strip()
                    return output
                if status in {"FAILED", "CANCELLED"}:
                    return {}
                await asyncio.sleep(2)
    try:
        return await asyncio.wait_for(request(), timeout=settings.llamaparse_timeout_seconds)
    except (httpx.HTTPError, TimeoutError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError):
        # Never log provider error bodies or headers: they can contain source text.
        logger.warning("Advanced PDF parsing unavailable; retaining local extraction")
        return {}


async def extract_pdf(content: bytes, settings, allow_cloud: bool = False) -> PDFResult:
    async with _PDF_GATE:
        result = await asyncio.to_thread(extract_pdf_locally, content, settings)
        candidates = [p.number for p in result.pages if p.needs_cloud]
        cloud = await parse_cloud_pages(content, candidates, settings) if allow_cloud else {}
        for page in result.pages:
            if page.number in cloud:
                page.text = cloud[page.number]
                page.tables = max(page.tables, int("| ---" in page.text or "<table" in page.text))
                page.notes = ["Advanced parsing can contain transcription errors; verify critical values against the original."]
            elif page.needs_cloud:
                page.notes.append("Advanced parsing was not used for this page; some content may be missing.")
        return result
