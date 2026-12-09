# PDF extraction and optional LlamaParse

## Processing

`core/pdf_extraction.py` uses PyMuPDF and pdfplumber per page, preserves detected
ruled tables as Markdown rows, and uses Tesseract for visible text in significant
image areas. OCR sends PNG bytes over stdin/stdout, without image temp files.
Extraction runs off the event loop, with at most two PDF jobs at once. The existing
FAISS/answering pipeline receives the extracted text; no model upgrade or
LlamaIndex migration is required. PDFs keep their normal retrieval path, avoiding
the spreadsheet-only prefix truncation in the existing answering code.

English OCR is included in the Docker image. To use other OCR languages, install
their Tesseract language packs and change `PDF_OCR_LANGUAGES`. The default limit
is ten OCR pages per file and fifteen seconds per OCR attempt; text extraction
continues on other pages. Unrecovered pages are explicitly marked in the source
text, rather than silently omitted. Photographs and diagrams require more than
OCR; local OCR does not claim to understand their meaning.

## Optional cloud parsing

The cloud fallback is disabled by default. To enable it **after real provider
validation**, configure an EU LlamaParse account and set these server variables:

```dotenv
LLAMAPARSE_ENABLED=true
LLAMA_CLOUD_API_KEY=<EU account API key, kept only in backend/.env>
LLAMAPARSE_TIER=agentic
LLAMAPARSE_MONTHLY_CREDIT_LIMIT=9000
```

Select **Pause jobs** when provider credits run out and disable auto-reload in the
LlamaParse billing dashboard. Do not enable paid credit purchases as part of this
pilot. The application cannot configure those provider billing controls.

The landing page shows an unchecked advanced-parsing option only when configured.
The user's choice is transmitted as multipart `allow_cloud_parsing`, saved on the
session, and checked by the processing pipeline. Existing clients omit the field
and remain local-only. The fallback uploader also remains local-only.

Only candidate pages (significant images, complex vector layouts, suspected
borderless or merged tables, and suspiciously sparse text) are copied into an
in-memory PDF sent to the fixed EU endpoint. More than twenty candidate pages
falls back entirely to local extraction. Parsed page numbers are mapped back to
the original document. Failed pages keep their local text and an extraction
note. Cloud output can contain transcription errors and needs source checking.

The v2 API is called using the existing httpx dependency. A billable POST is never
retried automatically. Polling has a total timeout. LlamaParse returns Markdown
for downstream Q&A; this change does not add an image gallery or original-image
download feature.

## Cost limits and privacy

`parse_budget:/app/var` persists **only credit counters**, not documents. SQLite
transactions enforce a shared monthly reservation cap across processes and
restarts. The application reserves 25 credits per submitted page regardless of
the selected tier, conservatively covering the highest supported base tier.
The configured cap cannot exceed 9,000 reservations per UTC calendar month.
Failed/time-out requests remain reserved because the provider may have charged
them. An unavailable ledger disables cloud calls. Never delete or reset the
volume during a month; doing so resets the application's spending protection.

These are application reservations, not a read of the provider's actual balance.
Other applications can consume the same provider account credits. Provider-side
**Pause jobs** and disabled auto-reload remain necessary for a free-only pilot.

The cloud upload disables parse caching and saved image assets. This **does not
mean zero retention**: the vendor documents 48-hour source-file retention for
Parse uploads and does not publish job-result retention. No persistent Files API
uploads or managed indexes are created. The checkbox and public privacy wording
explain the optional provider; enabling it changes the previous blanket
"nothing stored" claim.

## Validation and release gate

Install `backend/requirements-dev.txt` for tests; system
Tesseract is required for the OCR checks. From the repository root:

```bash
python -m pytest backend/tests -q
cd frontend
npm ci
npm run build
```

Tests cover actual synthetic PDFs and OCR, exact table values, original page
numbers, damaged/encrypted files, concurrency/restart-safe credit limits, and the
HTTP upload → processing WebSocket → in-memory source-content flow. Model calls
and LlamaParse responses are stubbed in integration tests. They **do not establish
real cloud extraction quality or answering-model accuracy**.

Before enabling cloud parsing in production, run representative real PDFs with
an actual EU key, compare cell associations/units/figure descriptions to the
originals, check job usage in the provider dashboard, and verify consent and
retention wording in the enabled UI. Local OCR/table extraction was deployed in
PR #20 and passed an actual production-browser upload/Q&A test. No EU key is
configured, so optional cloud parsing remains disabled and unvalidated live.
See `PDF_PARSING_VALIDATION.md` for the release evidence and limits.

For deployment, follow `DEPLOY.md`, retain the `parse_budget` volume, rebuild the
backend (to install Tesseract) and web image, and check `/api/health`. Existing
in-memory document sessions are lost on restart. Roll back by redeploying the
previous Git revision; leave the budget volume intact.

Provider references:

- https://developers.llamaindex.ai/llamaparse/parse/guides/api-reference/
- https://developers.llamaindex.ai/llamaparse/general/pricing/
- https://developers.llamaindex.ai/llamaparse/general/billing/
- https://developers.llamaindex.ai/llamaparse/general/data_retention/
