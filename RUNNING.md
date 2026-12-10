# Running the MVP locally

Requirements: Python 3.11+, Node 18+, an Anthropic API key (Claude Haiku 5.5).

## 1. Backend (http://127.0.0.1:8000)

```bash
cd backend
python3 -m venv .venv
# --only-binary avoids building `cryptography` from source (needed on x86_64 Python under Rosetta)
.venv/bin/pip install --only-binary=cryptography -r requirements.txt
cp .env.example .env        # then put your key in ANTHROPIC_API_KEY (or export it in your shell)
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Data (SQLite DB, uploads, report PDFs) goes to `backend/data/`. Delete that folder to reset.

## 2. Frontend (http://localhost:5173)

```bash
cd frontend
npm install
npm run dev
```

The dev server proxies `/api` to the backend on port 8000.

## 3. Try it with two users

1. Open http://localhost:5173 and sign in as `alice` (any name works; there is no password).
2. Create a workspace, then add `bob` as a member.
3. Upload a PDF, PPTX, XLSX or XLS file. The badge goes `pending → processing → ready`.
4. Search for a word, ask a question in chat, and generate a report.
5. Open a private/incognito window and sign in as `bob`. Bob sees the documents and reports but not Alice's chats.

## Configuration (env vars or `backend/.env`)

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Needed for chat and reports. Uploads and search work without it |
| `LLM_MODEL` | `claude-haiku-5-5` | Model for chat and reports |
| `DATA_DIR` | `backend/data` | Where the DB, uploads and PDFs are stored |
| `PDF_FONT_DIR` | `/System/Library/Fonts/Supplemental` | Arial TTFs for Unicode PDFs (macOS). If not found, PDFs fall back to Helvetica and replace non-Latin-1 characters |

## Code map

```
backend/app/
  main.py     API routes, stub auth, membership + chat-ownership checks
  worker.py   background thread polling the jobs table (extract, report)
  extract.py  MarkItDown → text (one page per document, 50k-char cap)
  llm.py      Claude calls: chat and report, all documents as context
  pdf.py      Markdown → HTML → PDF (fpdf2)
  db.py       SQLite schema and connections
  config.py   settings
frontend/src/
  api.ts      API client
  App.tsx     login, workspace picker, members, documents/search, chats, reports
```
