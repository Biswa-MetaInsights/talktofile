# PDF parsing validation — 9 December 2026

Status: **local OCR/table extraction deployed to https://talktofile.ai/** from
release commit `723976c6b7769c87b5cb8ca4ef8e45e487312c07` (PR #20).
Optional LlamaParse remains disabled; no EU API key is configured.

| Check | Result | Scope |
| --- | --- | --- |
| Automated backend checks | 33 passed | Actual synthetic PDFs/OCR plus simulated model/provider calls |
| Local OCR | Passed | Recovered “Friday” and “10:30” from an image-only PDF |
| Ruled table extraction | Passed | Headers, row associations, decimal amounts, dates and percentages preserved |
| Mixed text/scan PDF | Passed | Original page numbers and readable pages preserved |
| HTTP → WebSocket → source content | Passed | Consent omitted/false and true; tables and OCR reach the in-memory document |
| Cost protection | Passed | Concurrent reservations, restart persistence, month rollover, zero budget and page cap |
| Provider failure behavior | Passed with HTTP stubs | 401/402/429/500 retain local text, without billable POST retries |
| Frontend | Production build and TypeScript check passed | Existing bundle-size/browser-data warnings remain |
| Backend import | Passed | `import main` succeeds with a test-only API-key placeholder |
| Real-document local smoke checks | Completed | Ten-page US Treasury FY2024 executive summary and four existing product PDFs |
| Hetzner candidate runtime | Passed | Built the Docker image on the production host; actual table headers, row amounts, OCR and page markers passed without API calls |
| Visual browser review | Passed for deployed local path | Landing and live chat rendered; cloud option correctly absent while disabled |
| Live upload and Q&A | Passed | Browser uploaded a two-page table/scan PDF; actual answering pipeline returned 12 notebooks, 144.50 EUR, Friday at 10:30, notebook and pen |
| Live LlamaParse extraction quality | Pending | No actual EU API key available |
| Production deployment | Passed | Backend and web rebuilt; `docker compose up --wait` reported both healthy; previous image tags preserved for rollback |

The real-document checks establish successful local processing, not audited
accuracy. They exposed overly broad table inference; conservative ruled-table
detection now preserves ordinary financial-report prose and routes harder
layouts for optional cloud processing. The Treasury report completed local
processing in approximately six seconds in this test environment; that is not
a production performance guarantee.

The automated checks and standalone runtime check made no model/cloud API calls.
The final live upload/Q&A used the existing configured answering and embedding
models; those models were not upgraded. No LlamaParse calls were made. Live cloud
quality, arbitrary image understanding and multilingual OCR remain unverified.
