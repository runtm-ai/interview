# FUTURE — Deferred on purpose

Things we chose **not** to build in the 1-hour MVP, why, and what would trigger doing them.

## Documents and extraction

| Item | Why deferred | Trigger to build it |
|---|---|---|
| **Multi-page documents.** Split extracted text into pages/slides/sheets (MarkItDown's slide markers for PPTX, sheet headings for XLSX, `pypdf` page-by-page for PDF), store them as chunks with a locator ("page 3", "slide 5", "Sheet1"), and cite at that level. Once documents no longer fit in the prompt whole, chat and reports need a retrieval step (see Search). | MVP assumes every document is one page, so the whole text goes to the LLM | Users upload real decks, reports and multi-sheet workbooks |
| **Discovery: non-text content (images, diagrams, charts, scanned PDFs).** Decide how to bring this in: OCR for scanned pages (Azure Document Intelligence, Tesseract), image descriptions from a vision model (MarkItDown has an LLM plugin for this, and Claude accepts images and PDFs directly), chart data from the PPTX/XLSX XML. Measure quality, cost and time per page for each option on real files. | MVP is text only | Documents come back empty or answers miss what's in charts and diagrams |
| **Better XLSX handling** (formulas, merged cells, tables as structured data, all rows) | A text dump is enough to demo | Users ask numeric questions about spreadsheets |
| **Re-evaluate the extraction library at scale.** MarkItDown turns the whole file into one string in memory, which is fine for 25 MB but not for the README's 5 GB scenario. Options: stream page by page, or use a layout-aware parser (Docling, Unstructured, Azure Document Intelligence) for better tables and page numbers. It's behind `extract(path)`, so it's a contained swap. | Fastest way to handle three formats in an hour | Large files, poor table quality, missing page citations |
| **Multi-document upload.** Select or drag-and-drop several files at once; each becomes its own document and extraction job; per-file progress and errors (one failure doesn't fail the batch); optionally folder/zip upload. | One file per upload keeps the flow and error states simple | Users upload more than a few files per session; onboarding an existing document set |
| **Discovery: is the 25 MB per-file cap right?** Measure the size distribution of real customer files, how extraction time and memory grow with size and page count, and the LLM cost impact. Decide whether the cap should be higher, vary by file type (XLSX by rows, PDF by pages), or vary by plan. | 25 MB is a safe default for local dev; no data yet | Uploads get rejected for size, or the 5 GB scenario becomes real |
| **Large-file path** (direct-to-storage multipart upload, resumable, page-level fan-out) | 25 MB cap locally | The discovery above says the cap must go up |
| **Document delete, versioning, dedupe by content hash** | Not in the core requirements | Storage costs, duplicate search results |

## Search, chat and reports

| Item | Why deferred | Trigger to build it |
|---|---|---|
| **Better search.** Step 1: SQLite FTS5 / Postgres full-text (ranking, word stemming). Step 2: embeddings + hybrid search with reranking. Needed for retrieval once documents are multi-page or there are too many to send to the LLM whole. | MVP uses a plain `LIKE` substring match | Search results are poor, or documents stop fitting in the prompt |
| **Real agent for reports.** Replace the single LLM call with a tool-using loop (`search_documents`, `read_document`), multi-step planning, iteration limits and progress tracking. | One LLM call is the simplest thing that produces a report | Reports need to cover more documents than fit in one prompt, or need multi-step reasoning |
| **Agent code execution** (Python over spreadsheets, charts in reports) | Needs a real sandbox (see INFRA.md §3) | Reports need calculations or charts |
| **Report improvements:** DOCX export, branded PDF templates, charts in reports, scheduled/recurring reports, sharing a report by link | Plain PDF proves the flow | Users share reports outside the app |
| **Shared chat threads.** The README asks for members to see each other's chats; the MVP keeps chats private. Add a "share with workspace" option (read-only first, then collaborative threads where several people post). | Private threads were a deliberate MVP decision | Teams want to build on each other's questions |
| **Choose which documents a chat uses** (pin documents per chat or per message) | Chat uses all documents to stay simple | Workspaces get large or mix unrelated topics |
| **Citations that link to the exact page/slide** | Document-level citations are enough for one-page documents | Multi-page documents (above) |
| **Streaming for chat and agent runs.** Chat: stream answer tokens over SSE. Agent: stream progress events ("searching 'Q3 revenue'…", "reading deck.pptx slide 4", "drafting report") plus the model's summarized reasoning, so users see *why* it's doing what it's doing. Save the step log on the run so other members can replay it. | Non-streaming calls with a spinner are enough for a demo | Long waits with no feedback; users need to trust or debug agent output |
| **Agent run cancellation, cost/token display** | Status badge is enough | Long or expensive runs |
| **Model choice per task.** MVP uses Claude Haiku 5.5 for everything. Evaluate a stronger model (Claude Sonnet 5.5 or Opus 5.5) for reports, keeping Haiku for chat. The model ID is one `LLM_MODEL` setting, so this is a config change plus an eval. | We have a Haiku API key; it's fast and cheap | Reports miss things or reason poorly across many documents |
| **Evals for chat and report quality** | No time in an hour | Before changing prompts or models in production |

## Users, access and data protection

| Item | Why deferred | Trigger to build it |
|---|---|---|
| **Real auth / login.** Replace the username picker and `X-User-Id` header with a real identity provider (OIDC via Auth0 / Cognito / WorkOS / Clerk): sign-up/login, password reset or magic link, Google/Microsoft SSO, enterprise SAML later. The API validates JWTs or session cookies; the existing membership checks stay. Add invites by email and logout/session expiry. | README: stubbed login is fine; the stub is trivially spoofable | Before any real user data or any deployment outside localhost |
| **Role-based access to documents.** Workspace roles (owner / editor / viewer) and per-document permissions: who can upload, view, delete, or use a document in chat and reports. Chat and reports must only include documents the user is allowed to see, so access checks have to happen in retrieval too, not just in the UI. | Everyone has the same permissions in the MVP | Workspaces mix people who shouldn't see every document |
| **Discovery: sensitive data handling.** Decide how to handle PII and confidential content before it reaches the LLM: detection (Microsoft Presidio, cloud DLP services), masking or redaction before sending and un-masking in the answer, per-workspace "never send to LLM" flags, data retention and deletion policies, zero-data-retention options with the LLM provider, encryption at rest, and audit logs of what was sent. | MVP sends document text to the Anthropic API as-is | Any real customer data, especially regulated (health, finance, HR) |
| **Usage quotas, rate limiting, cost tracking per workspace** | Single local user | Multi-tenant deployment |
| **Tenant data isolation review** | Not needed for a local demo | Enterprise customers |

## Platform

| Item | Why deferred | Trigger to build it |
|---|---|---|
| **Cloud storage.** Replace local disk (`./data/uploads`, `./data/reports`) with object storage (S3 / GCS / Azure Blob) behind the existing `Storage` interface: presigned direct-from-browser uploads and downloads, a bucket per environment, server-side encryption, lifecycle rules, keys namespaced by workspace. | Local disk needs zero setup | Any deployment beyond one machine (several servers can't share a local disk) |
| **Real-time collaboration** (WebSocket/SSE, presence, typing indicators) | Polling every 3s is enough | More than a handful of concurrent users per workspace |
| **Tests beyond smoke tests, CI/CD, IaC** | README marks CI/CD out of scope | Second contributor / first deploy |
