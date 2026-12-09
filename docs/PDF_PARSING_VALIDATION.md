# PDF parsing validation — 9 December 2026

Status: implemented on the feature branch; **not deployed**.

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
| Visual browser review | Pending | Local preview was not reachable from the verification environment |
| Live LlamaParse extraction quality | Pending | No actual EU API key available |
| Production deployment | Pending | Hetzner browser is signed out |

The real-document checks establish successful local processing, not audited
accuracy. They exposed overly broad table inference; conservative ruled-table
detection now preserves ordinary financial-report prose and routes harder
layouts for optional cloud processing. The Treasury report completed local
processing in approximately six seconds in this test environment; that is not
a production performance guarantee.

No paid model or parsing API calls were made during these checks. Existing
answering/embedding models remain unchanged. Live cloud quality, arbitrary image
understanding, multilingual OCR and production UI behavior are not yet verified.
