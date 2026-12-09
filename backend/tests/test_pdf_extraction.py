"""Synthetic local PDF regressions; cloud calls use an HTTP stub, never credits."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import io
import json
import sys
from pathlib import Path

import fitz
import httpx
import pytest
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.config import Settings
from core import pdf_extraction as pdf


def settings(tmp_path, **overrides):
    return Settings(openai_api_key="test-only", _env_file=None,
                    llamaparse_budget_db=str(tmp_path / "credits.sqlite3"), **overrides)


def make_pdf(*pages, scanned=()):
    """One text/table page per spec; optionally rasterize selected 1-based pages."""
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=(600, 800))
    for spec in pages:
        c.setFont("Helvetica", 14)
        c.drawString(40, 750, spec.get("text", "Quarterly business report. All amounts are in EUR."))
        if "rows" in spec:
            table = Table(spec["rows"], colWidths=[155] * len(spec["rows"][0]))
            table.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 1, colors.black),
                ("FONT", (0, 0), (-1, -1), "Helvetica", 13),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, -1), 12),
            ]))
            _, h = table.wrap(500, 600)
            table.drawOn(c, 40, 700 - h)
        c.showPage()
    c.save()
    data = stream.getvalue()
    if not scanned:
        return data
    with fitz.open(stream=data, filetype="pdf") as original, fitz.open() as output:
        for i, page in enumerate(original, 1):
            if i in scanned:
                image = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                target = output.new_page(width=600, height=800)
                target.insert_image(target.rect, stream=image.tobytes("png"))
            else:
                output.insert_pdf(original, from_page=i - 1, to_page=i - 1)
        return output.tobytes()


ROWS = [["Product", "Quantity", "Amount EUR"], ["Notebooks", "12", "144.50"], ["Pens", "7", "21.00"]]


def test_table_headers_and_cell_associations_survive(tmp_path):
    result = pdf.extract_pdf_locally(make_pdf({"rows": ROWS}), settings(tmp_path))
    assert result.has_tables
    assert "| Product | Quantity | Amount EUR |" in result.text
    assert "| Notebooks | 12 | 144.50 |" in result.text
    assert result.text.count("144.50") == 1
    assert "Quarterly business report" in result.text


def test_borderless_table_is_routed_without_splitting_prose(tmp_path):
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=(600, 800))
    for y, row in zip([700, 670, 640], ROWS):
        for x, text in zip([40, 220, 400], row):
            c.drawString(x, y, text)
    c.save()
    result = pdf.extract_pdf_locally(stream.getvalue(), settings(tmp_path))
    assert result.pages[0].needs_cloud
    assert "Notebooks" in result.text and "144.50" in result.text


def test_prose_fragments_are_not_treated_as_table_rows():
    assert pdf._table_markdown([["Paragraph with 2026 figures", ""], ["continued prose", ""], ["", "in loans"]]) == ""


@pytest.mark.parametrize("amount", ["0", "-12.40", "1,234.56", "1.234,56", "99.99%", "2026-12-09", "10:30"])
def test_table_values_are_not_rewritten(tmp_path, amount):
    result = pdf.extract_pdf_locally(make_pdf({"rows": [["Name", "Value"], ["Exact", amount]]}), settings(tmp_path))
    assert f"| Exact | {amount} |" in result.text


def test_scanned_page_recovers_real_text_with_local_ocr(tmp_path):
    result = pdf.extract_pdf_locally(make_pdf({"text": "Meeting Friday at 10:30. Bring notebook and pen."}, scanned=(1,)), settings(tmp_path))
    assert "Friday" in result.text and "10:30" in result.text
    assert result.pages[0].needs_cloud


def test_mixed_pdf_preserves_original_page_numbers(tmp_path):
    result = pdf.extract_pdf_locally(make_pdf({"text": "First page of a mixed document."},
        {"text": "Scanned second page. Payment due on Friday."}, {"rows": ROWS}, scanned=(2,)), settings(tmp_path))
    assert "[Page 1]" in result.text and "[Page 2]" in result.text and "[Page 3]" in result.text
    assert "Payment due" in result.pages[1].text
    assert "144.50" in result.pages[2].text


def test_ocr_disabled_reports_missing_content(tmp_path):
    result = pdf.extract_pdf_locally(make_pdf({}, scanned=(1,)), settings(tmp_path, pdf_ocr_enabled=False))
    assert result.text == ""
    assert result.pages[0].needs_cloud


def test_page_limit_rejects_before_processing(tmp_path):
    with pytest.raises(ValueError, match="processing limit"):
        pdf.extract_pdf_locally(make_pdf({}, {}), settings(tmp_path, pdf_max_pages=1))


def test_encrypted_pdf_has_actionable_error(tmp_path):
    with fitz.open(stream=make_pdf({}), filetype="pdf") as doc:
        data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="password")
    with pytest.raises(ValueError, match="password protected"):
        pdf.extract_pdf_locally(data, settings(tmp_path))


def test_corrupt_pdf_has_actionable_error(tmp_path):
    with pytest.raises(ValueError, match="damaged"):
        pdf.extract_pdf_locally(b"%PDF-1.7 corrupt data", settings(tmp_path))


def test_budget_is_atomic_persistent_and_rolls_over(tmp_path):
    path = str(tmp_path / "budget.sqlite3")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: pdf.reserve_credits(path, 25, 100, "2026-12"), range(20)))
    assert sum(results) == 4
    assert not pdf.reserve_credits(path, 1, 100, "2026-12")
    assert pdf.reserve_credits(path, 100, 100, "2027-01")


def mock_api(monkeypatch, handler):
    factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(pdf.httpx, "AsyncClient", factory)


def test_cloud_sends_only_selected_pages_and_restores_original_numbers(tmp_path, monkeypatch):
    requests = []
    def handler(request):
        requests.append(request)
        assert request.url.host == "api.cloud.eu.llamaindex.ai"
        assert request.headers["Authorization"] == "Bearer test-key"
        if request.method == "POST":
            body = request.read()
            assert b'"disable_cache": true' in body
            assert b'"images_to_save": []' in body
            # Inspect the actual multipart PDF sent to the provider.
            start = body.index(b"%PDF-")
            end = body.index(b"%%EOF", start) + len(b"%%EOF")
            with fitz.open(stream=body[start:end], filetype="pdf") as selected:
                assert len(selected) == 2
                assert "Second" in selected[0].get_text()
                assert "Fourth" in selected[1].get_text()
                assert "First" not in "".join(p.get_text() for p in selected)
            return httpx.Response(200, json={"id": "pjb-test", "status": "PENDING"})
        return httpx.Response(200, json={"job": {"status": "COMPLETED"}, "markdown": {"pages": [
            {"page_number": 1, "success": True, "markdown": "Second parsed"},
            {"page_number": 2, "success": True, "markdown": "Fourth parsed"}]}})
    mock_api(monkeypatch, handler)
    result = asyncio.run(pdf.parse_cloud_pages(make_pdf(*[{"text": t} for t in ["First", "Second", "Third", "Fourth"]]),
        [2, 4], settings(tmp_path, llamaparse_enabled=True, llama_cloud_api_key="test-key")))
    assert result == {2: "Second parsed", 4: "Fourth parsed"}
    assert len(requests) == 2


@pytest.mark.parametrize("status", [401, 402, 429, 500])
def test_cloud_errors_do_not_retry_billable_requests(tmp_path, monkeypatch, status):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(status, json={"detail": "private provider response"})
    mock_api(monkeypatch, handler)
    config = settings(tmp_path, llamaparse_enabled=True, llama_cloud_api_key="test-key")
    assert asyncio.run(pdf.parse_cloud_pages(make_pdf({}), [1], config)) == {}
    assert len(requests) == 1
    # Failed jobs remain reserved, protecting against uncertain provider charges.
    assert not pdf.reserve_credits(config.llamaparse_budget_db, 9000, 9000)


def test_cloud_requires_consent(tmp_path, monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Cloud contacted without consent")
    monkeypatch.setattr(pdf, "parse_cloud_pages", forbidden)
    result = asyncio.run(pdf.extract_pdf(make_pdf({}, scanned=(1,)),
        settings(tmp_path, llamaparse_enabled=True, llama_cloud_api_key="test-key")))
    assert result.text


@pytest.mark.parametrize("overrides", [{}, {"llamaparse_enabled": True},
    {"llama_cloud_api_key": "test-key"}, {"llamaparse_enabled": True, "llama_cloud_api_key": "test-key", "llamaparse_monthly_credit_limit": 0}])
def test_unconfigured_cloud_never_calls_provider(tmp_path, monkeypatch, overrides):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected provider request")
    mock_api(monkeypatch, forbidden)
    assert asyncio.run(pdf.parse_cloud_pages(make_pdf({}), [1], settings(tmp_path, **overrides))) == {}


def test_cloud_page_cap_is_all_or_nothing(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Page cap exceeded")
    mock_api(monkeypatch, forbidden)
    assert asyncio.run(pdf.parse_cloud_pages(make_pdf({}, {}), [1, 2],
        settings(tmp_path, llamaparse_enabled=True, llama_cloud_api_key="test-key", llamaparse_max_pages_per_file=1))) == {}


def test_partial_cloud_failure_keeps_local_text_and_page_warning(tmp_path, monkeypatch):
    async def partial_result(*args, **kwargs):
        return {2: "| Product | Amount |\n| --- | --- |\n| Pens | 21.00 |"}
    monkeypatch.setattr(pdf, "parse_cloud_pages", partial_result)
    result = asyncio.run(pdf.extract_pdf(make_pdf({"text": "First page is still readable after OCR."},
        {"text": "Second page"}, scanned=(1, 2)), settings(tmp_path), allow_cloud=True))
    assert "First page is still readable" in result.pages[0].text
    assert any("not used" in n for n in result.pages[0].notes)
    assert result.pages[1].tables == 1
    assert "[Page 2]" in result.text


def test_ocr_missing_binary_still_preserves_other_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf.shutil, "which", lambda _: None)
    result = asyncio.run(pdf.extract_pdf(make_pdf({"text": "Readable original first page."}, {}, scanned=(2,)), settings(tmp_path)))
    assert "Readable original first page" in result.text
    assert "[Page 2]" in result.text
    assert "No readable text recovered" in result.text
