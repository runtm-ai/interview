# SPEC — Collaborative Workspace (MVP)

> Source: `README.md`. Target: a working local MVP in **~60 minutes**.
> Companion docs: `INFRA.md` (how this goes to production), `FUTURE.md` (deliberately deferred work).

---

## 1. Goal

A local web app where users in a shared workspace can upload PDF/PPTX/XLSX/XLS files,
search the extracted text, chat with Claude about all the workspace documents, and
generate a downloadable PDF report from them.

**Rule for the hour:** every requirement below works end to end in the simplest form,
and nothing gets polished. If a choice is between "works" and "scales", pick "works"
locally and write the scaling story in `INFRA.md`.

**MVP assumptions that make this fit in an hour:**
- Every document is **one page of text** (no images, diagrams or multi-page handling).
- Every document is small enough to **send to the LLM whole**, so there is no chunking or retrieval step.
- One file per upload, 25 MB max.

---

## 2. Core requirements (MVP)

| # | Requirement (from README) | MVP interpretation | Done when |
|---|---|---|---|
| R1 | Upload PDF, PPTX, XLSX to a workspace | Also accepts legacy Excel `.xls`. **One file per upload request** → file saved to local disk → `documents` row with status `pending` | User uploads each type one at a time; each shows in the doc list with a status; more than one file, a file > 25 MB or an unsupported type returns a clear 400 error |
| R2 | Extract content to enable search | Background job converts the file to text with MarkItDown and stores it on the document. Search is a simple case-insensitive substring match (`LIKE`) over that text | Status moves `pending → processing → ready` (or `failed` with an error message); searching a word returns the documents that contain it, with a short snippet |
| R3 | Chat against one or more documents | Chat always uses **all ready documents in the workspace**; no picker. Their full text + the chat history + the question go to Claude in one call | Answer names the document(s) it used; history persists |
| R4 | Trigger an agent run that produces a report | "Generate report" with a prompt → background job → **one Claude call** with all document text → Markdown → rendered to a **downloadable PDF** | Run shows `queued → running → done/failed`; user downloads the PDF |
| R5 | Multiple users in a workspace | Stubbed login (pick a username, case-insensitive); after login a picker lists **all workspaces** and opening one makes you a member; members see all **documents and reports**. **Chat threads are private to the user who created them** (see ambiguity #5: this differs from the README) | Two browser windows as different users see each other's uploads and reports, but only their own chats |

### Non-functional (MVP level)
- **Loading/error states** (README calls these out for `/frontend`): upload progress, extraction status badges, chat "thinking…" state, report status, readable error messages for failed extraction or LLM errors.
- **Runs with one command per side** (`backend`, `frontend`), plus the team's existing Anthropic API key in `ANTHROPIC_API_KEY` (loaded from a git-ignored `.env`, never committed).

---

## 3. Stack (chosen for speed)

| Layer | Choice | Why |
|---|---|---|
| Backend | Python + FastAPI | Python has the best document tooling; fast to scaffold |
| Extraction | Microsoft MarkItDown (`markitdown[pdf,pptx,xlsx,xls]`) | One library converts PDF, PPTX, XLSX and XLS to Markdown |
| DB | SQLite | Zero setup |
| Search | SQL `LIKE '%term%'` (case-insensitive) on `documents.content_md` | Simplest thing that works; no index to build. Fine for a handful of one-page documents |
| Files | Local disk `./data/uploads/{workspace_id}/{doc_id}` and `./data/reports/{run_id}.pdf` | Swap for cloud storage later behind a `Storage` interface |
| Background jobs | In-process worker thread polling a `jobs` table | No Redis/Celery to install; survives restarts; same shape as a real queue |
| LLM | Anthropic Python SDK, model **`claude-haiku-5-5`** (Claude Haiku 5.5) for chat and reports; model ID in one config value (`LLM_MODEL`) | We already have an API key for it; fast and cheap |
| PDF report | `markdown` (Markdown → HTML) + `fpdf2` (`write_html` → PDF) | Pure Python, no system libraries to install (unlike WeasyPrint). Needs a bundled Unicode TTF font (e.g. DejaVuSans) because fpdf2's built-in fonts fail on characters like `–` or curly quotes that the LLM often writes |
| Frontend | React + Vite (TypeScript) | Fast scaffold; polls every 3s for status updates |
| Auth | `X-User-Id` header from a username picker stored in localStorage | README says stubbed login is fine |

---

## 4. Data model

```
users(id, name)
workspaces(id, name)
memberships(user_id, workspace_id)
documents(id, workspace_id, uploaded_by, filename, mime, size, path,
          status[pending|processing|ready|failed], error,
          content_md,            -- full extracted text (one page)
          created_at)
chats(id, workspace_id, owner_id, title, created_at)        -- private to owner_id
messages(id, chat_id, role[user|assistant], content, created_at)
report_runs(id, workspace_id, created_by, prompt,
            status[queued|running|done|failed], report_md, pdf_path, error,
            created_at, finished_at)
jobs(id, type[extract|report], ref_id, status, attempts, error, created_at)
```

## 5. API

```
POST /login                          {name} -> {user}            (create-or-get, case-insensitive)
GET  /workspaces                     ALL workspaces (+ member/document counts, is_member)
POST /workspaces                     {name}
POST /workspaces/{id}/join                                       (open a workspace = become a member)
GET  /workspaces/{id}/members        read-only member list

POST /workspaces/{id}/documents      multipart, exactly ONE file -> 202 + doc (status pending)
GET  /workspaces/{id}/documents      list with status (frontend polls)
GET  /documents/{id}/file            download the original file (any workspace member)
GET  /workspaces/{id}/search?q=      [{doc_id, filename, snippet}]

POST /workspaces/{id}/chats          {title?}            -> chat owned by current user
GET  /workspaces/{id}/chats          current user's chats only
GET  /chats/{id}/messages            404 unless current user owns the chat
POST /chats/{id}/messages            {content} -> assistant reply (non-streaming)

POST /workspaces/{id}/reports        {prompt} -> 202 + run
GET  /workspaces/{id}/reports        list with status (visible to all members)
GET  /reports/{id}/pdf               download the PDF (Content-Disposition: attachment)
```

Access rules:
- Every workspace route checks membership (403 otherwise).
- Chat routes also check `chats.owner_id == current user`. Return 404 rather than 403 so other people's chat IDs aren't revealed.

## 6. Extraction

**Library:** Microsoft [MarkItDown](https://github.com/microsoft/markitdown), installed as
`markitdown[pdf,pptx,xlsx,xls]` (the `xls` extra adds `xlrd` for legacy Excel files). The `extract` job does:

```python
from markitdown import MarkItDown
md = MarkItDown()                              # no LLM/OCR plugins enabled
doc.content_md = md.convert(path).text_content # whole file → one Markdown string
```

- **One document = one page = one text blob.** No chunking, page splitting or page numbers. Citations name the document only.
- **Text only.** Images, charts and diagrams are ignored; no OCR. Empty output → document `ready` with a warning "no extractable text".
- **Safety cap:** if the text is longer than ~50,000 characters (a file that clearly isn't "one page"), keep the first 50,000, mark the document "truncated" and show it in the UI. This keeps the "send everything to the LLM" approach from blowing up.
- Conversion errors (corrupt or password-protected file) → document `failed` with the error shown to the user.
- Keep it behind an `extract(path) -> str` function so it can grow into page-level chunking later (see FUTURE.md).

## 7. Chat (R3)

One Claude call per user message:
- **System prompt:** "Answer using only the workspace documents below. Name the document(s) you used. If the answer isn't in them, say so."
- **Context:** every `ready` document in the workspace, each wrapped as `<document name="…">…</document>`, followed by this chat's previous messages and the new question.
- **Context budget:** if the combined document text would pass ~100K tokens (≈400K characters), include the most recent documents up to that limit and tell the user which ones were left out. This matters for cost too: Haiku 5.5 charges more per token beyond 100K-token prompts.
- Non-streaming, with a "thinking…" state in the UI.

## 8. Report (R4)

The "agent" is a **single LLM call**, not a tool loop:
1. User enters a prompt ("Summarize risks across these documents") → `report_runs` row + `report` job → 202.
2. The worker sends Claude the same document context as chat plus the prompt, with instructions to write a Markdown report with headings, bullet points and a "Sources" section listing document names.
3. Convert Markdown → HTML (`markdown`, with the `tables` extension) → PDF (`fpdf2.write_html`, Unicode font) → save to `./data/reports/{run_id}.pdf`.
4. Run becomes `done`. All workspace members see it in the reports list and can download the PDF.

Failures (LLM error, PDF rendering error) mark the run `failed` with the message. If PDF rendering fails, still save `report_md` so the content isn't lost.

## 9. Time plan (60 min)

| Min | Work |
|---|---|
| 0–5 | Run MarkItDown and `fpdf2` on one sample of each type to confirm the output and the font setup |
| 5–15 | FastAPI scaffold, SQLite schema, stub login, workspaces, membership |
| 15–25 | Single-file upload, jobs worker, `extract` job, `LIKE` search endpoint |
| 25–33 | Chat: private threads, one Claude call with all documents |
| 33–42 | Report: `report` job, one Claude call, Markdown → PDF, download endpoint |
| 42–55 | React UI: login picker, workspace page (docs list + upload, search box, my chats, reports list with download), polling every 3s |
| 55–60 | Smoke test with two users and one file of each type |

**Cut list if behind schedule (in order):** search UI (keep the endpoint) → multiple chat threads (one thread per user per workspace) → PDF styling (plain text PDF) → workspace picker (open the first workspace automatically).

---

## 10. Decisions and open questions

### Decided
1. **Agent = one Claude call.** No tool loop, no code execution. Simplicity first.
2. **Report = downloadable PDF**, generated from the LLM's Markdown.
3. **Search = simplest possible:** substring `LIKE` over each document's text. No FTS, no embeddings.
4. **Chat always uses all ready workspace documents.** No document picker.
5. **Chat threads are private to each user.** Documents and reports stay shared across the workspace.
6. **Everyone in a workspace has the same permissions.** No roles; no delete in the MVP. Users can belong to several workspaces.
    **All workspaces are open:** every user sees every workspace and joins by opening it (no invites). Role-based access is in FUTURE.md.
7. **Documents are text only.** Images, diagrams and charts are ignored.
8. **25 MB per-file cap**, one file per upload.
9. **Sending document text to the Anthropic API is acceptable for the MVP**, using Claude Haiku 5.5 (`claude-haiku-5-5`) with our existing key.
10. **Every document is one page.** No page splitting or page-level citations.

### Still open ⚠️
11. **Private chats vs the README.** The README says members should "see each other's uploads/chats". With private threads the MVP meets that for uploads (and reports) but not chats. Be ready to defend this in the review, or make chats read-only visible to other members later (FUTURE.md has a "Shared chat threads" item).
12. **"pdc" read as PDF.** Confirm the report format is PDF.
13. **What if someone uploads a long document anyway?** Nothing stops it. The 50,000-character truncation (§6) and the ~100K-token context budget (§7) keep the app working, but answers will miss truncated content.
14. **Doc naming mismatch.** The README asks for `infra/architecture.md` inside `/frontend`, `/backend`, `/infra` folders; this plan uses `INFRA.md` at the root. Move it before submitting.
15. **Duplicate uploads.** Each upload becomes a new document; no dedupe.
16. **Is Haiku's report quality good enough?** Check during the smoke test. Switching models is a one-line `LLM_MODEL` change.

---

## 11. Explicitly out of scope
Multi-file upload, multi-page documents, images/diagrams, real auth/SSO, roles, cloud storage,
streaming, tool-using agents, code execution, semantic search, sensitive-data masking,
CI/CD, IaC, document deletion/versioning. See `FUTURE.md`.
