"""HTTP API (SPEC §5). All routes live under /api."""

import logging
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from . import worker
from .config import ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, UPLOAD_DIR
from .db import get_conn, init_db, now
from .llm import LLMError, chat_reply

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    thread, stop = worker.start()
    yield
    stop.set()
    thread.join(timeout=5)


app = FastAPI(title="Collaborative Workspace MVP", lifespan=lifespan)
api = APIRouter(prefix="/api")


# --- auth stub + access checks ------------------------------------------------------

def current_user(x_user_id: int | None = Header(default=None)) -> dict:
    """Stubbed login: the frontend sends the user id it got from POST /login."""
    if x_user_id is None:
        raise HTTPException(401, "Not logged in")
    with get_conn() as conn:
        user = conn.execute("SELECT id, name FROM users WHERE id = ?", (x_user_id,)).fetchone()
    if user is None:
        raise HTTPException(401, "Unknown user")
    return dict(user)


def require_member(conn, user_id: int, workspace_id: int) -> None:
    row = conn.execute(
        "SELECT 1 FROM memberships WHERE user_id = ? AND workspace_id = ?", (user_id, workspace_id)
    ).fetchone()
    if row is None:
        raise HTTPException(403, "You are not a member of this workspace")


def require_own_chat(conn, user_id: int, chat_id: int) -> dict:
    chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    # 404 (not 403) for other people's chats, so chat ids aren't revealed (SPEC §5).
    if chat is None or chat["owner_id"] != user_id:
        raise HTTPException(404, "Chat not found")
    require_member(conn, user_id, chat["workspace_id"])
    return dict(chat)


# --- users & workspaces -------------------------------------------------------------

class LoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@api.post("/login")
def login(body: LoginIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Name is required")
    with get_conn() as conn:
        # Case-insensitive: "Jota" and "jota" are the same person. If older data has
        # both spellings, the oldest account wins.
        user = conn.execute(
            "SELECT id, name FROM users WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1", (name,)
        ).fetchone()
        if user is None:
            user_id = conn.execute("INSERT INTO users (name) VALUES (?)", (name,)).lastrowid
            user = {"id": user_id, "name": name}
    return dict(user)


@api.get("/workspaces")
def list_workspaces(user=Depends(current_user)):
    """MVP: every workspace is open. Everyone sees all of them and joins by opening one."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT w.id, w.name, w.created_at, "
            "(SELECT COUNT(*) FROM memberships m WHERE m.workspace_id = w.id) AS member_count, "
            "(SELECT COUNT(*) FROM documents d WHERE d.workspace_id = w.id) AS document_count, "
            "EXISTS (SELECT 1 FROM memberships m WHERE m.workspace_id = w.id AND m.user_id = ?) AS is_member "
            "FROM workspaces w ORDER BY w.name COLLATE NOCASE, w.id",
            (user["id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@api.post("/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, user=Depends(current_user)):
    # Collapse repeated spaces so "Q3  Plan" and "Q3 Plan" count as the same name.
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(400, "Workspace name is required")
    with get_conn() as conn:
        # Names are unique, ignoring capitalization: everyone picks workspaces by name.
        taken = conn.execute(
            "SELECT name FROM workspaces WHERE name = ? COLLATE NOCASE LIMIT 1", (name,)
        ).fetchone()
        if taken:
            raise HTTPException(409, f'A workspace named "{taken["name"]}" already exists. Open it or pick another name.')
        ws_id = conn.execute(
            "INSERT INTO workspaces (name, created_at) VALUES (?, ?)", (name, now())
        ).lastrowid
        conn.execute("INSERT INTO memberships (user_id, workspace_id) VALUES (?, ?)", (user["id"], ws_id))
    return {"id": ws_id, "name": name, "member_count": 1, "document_count": 0, "is_member": 1}


@api.post("/workspaces/{ws_id}/join")
def join_workspace(ws_id: int, user=Depends(current_user)):
    """Opening a workspace makes you a member, so all the membership checks keep working."""
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (ws_id,)).fetchone() is None:
            raise HTTPException(404, "Workspace not found")
        conn.execute(
            "INSERT OR IGNORE INTO memberships (user_id, workspace_id) VALUES (?, ?)", (user["id"], ws_id)
        )
    return {"ok": True}


@api.get("/workspaces/{ws_id}/members")
def list_members(ws_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        rows = conn.execute(
            "SELECT u.id, u.name FROM users u JOIN memberships m ON m.user_id = u.id "
            "WHERE m.workspace_id = ? ORDER BY u.name",
            (ws_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# --- documents ----------------------------------------------------------------------

DOC_COLUMNS = (
    "d.id, d.filename, d.size, d.status, d.error, d.warning, d.created_at, "
    "u.name AS uploaded_by, LENGTH(d.content_md) AS text_length"
)


def _save_upload(upload: UploadFile, dest: Path) -> int:
    """Stream to disk, stopping as soon as the size limit is passed."""
    size = 0
    with dest.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                break
            out.write(chunk)
    if size > MAX_UPLOAD_BYTES:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "File is empty")
    return size


@api.post("/workspaces/{ws_id}/documents", status_code=202)
async def upload_document(ws_id: int, request: Request, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)

    form = await request.form()
    files = [f for f in form.getlist("file") if isinstance(f, UploadFile)]
    if len(files) != 1:
        raise HTTPException(400, "Upload exactly one file at a time (form field 'file')")
    upload = files[0]
    filename = Path(upload.filename or "").name
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Unsupported file type '{ext or 'none'}'. Allowed: PDF, PPTX, XLSX, XLS")

    ws_dir = UPLOAD_DIR / str(ws_id)
    ws_dir.mkdir(parents=True, exist_ok=True)
    tmp = ws_dir / f"incoming-{user['id']}-{id(upload)}{ext}"
    size = await run_in_threadpool(_save_upload, upload, tmp)

    with get_conn() as conn:
        doc_id = conn.execute(
            "INSERT INTO documents (workspace_id, uploaded_by, filename, size, path, created_at) "
            "VALUES (?, ?, ?, ?, '', ?)",
            (ws_id, user["id"], filename, size, now()),
        ).lastrowid
        final = ws_dir / f"{doc_id}{ext}"
        shutil.move(tmp, final)
        conn.execute("UPDATE documents SET path = ? WHERE id = ?", (str(final), doc_id))
        worker.enqueue(conn, "extract", doc_id)
        doc = conn.execute(
            f"SELECT {DOC_COLUMNS} FROM documents d JOIN users u ON u.id = d.uploaded_by WHERE d.id = ?",
            (doc_id,),
        ).fetchone()
    return dict(doc)


@api.get("/workspaces/{ws_id}/documents")
def list_documents(ws_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        rows = conn.execute(
            f"SELECT {DOC_COLUMNS} FROM documents d JOIN users u ON u.id = d.uploaded_by "
            "WHERE d.workspace_id = ? ORDER BY d.created_at DESC, d.id DESC",
            (ws_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _plain(md: str) -> str:
    """Markdown -> readable text for search snippets (drop comments, heading marks, table rules)."""
    md = re.sub(r"<!--.*?-->", " ", md, flags=re.S)
    md = re.sub(r"^\s*#{1,6}\s*", "", md, flags=re.M)
    md = re.sub(r"^\s*\|?\s*:?-{3,}.*$", "", md, flags=re.M)
    md = md.replace("|", " ")
    return re.sub(r"\s+", " ", md).strip()


MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}


@api.get("/documents/{doc_id}/file")
def download_document(doc_id: int, user=Depends(current_user)):
    """Original uploaded file, for any member of the document's workspace."""
    with get_conn() as conn:
        doc = conn.execute("SELECT workspace_id, filename, path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if doc is None:
            raise HTTPException(404, "Document not found")
        require_member(conn, user["id"], doc["workspace_id"])
    path = Path(doc["path"])
    if not path.is_file():
        raise HTTPException(404, "The file is missing from storage")
    return FileResponse(
        path,
        media_type=MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        filename=doc["filename"],  # original name, sent in Content-Disposition
    )


@api.get("/workspaces/{ws_id}/search")
def search(ws_id: int, q: str, user=Depends(current_user)):
    """SPEC §3: plain case-insensitive substring search over each document's text."""
    q = q.strip()
    if not q:
        return []
    pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        rows = conn.execute(
            "SELECT id, filename, content_md FROM documents "
            "WHERE workspace_id = ? AND status = 'ready' "
            "AND (content_md LIKE ? ESCAPE '\\' OR filename LIKE ? ESCAPE '\\') "
            "ORDER BY created_at DESC LIMIT 50",
            (ws_id, pattern, pattern),
        ).fetchall()

    results = []
    for r in rows:
        text = _plain(r["content_md"] or "")
        i = text.lower().find(q.lower())  # LIKE is case-insensitive for ASCII only
        start = max(0, i - 80) if i >= 0 else 0
        snippet = text[start : start + 220].replace("\n", " ")
        results.append({
            "doc_id": r["id"],
            "filename": r["filename"],
            "snippet": ("…" if start > 0 else "") + snippet + ("…" if start + 220 < len(text) else ""),
        })
    return results


# --- chats (private to their owner) -------------------------------------------------

class ChatIn(BaseModel):
    title: str | None = Field(default=None, max_length=100)


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


@api.get("/workspaces/{ws_id}/chats")
def list_chats(ws_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        rows = conn.execute(
            "SELECT id, title, created_at FROM chats WHERE workspace_id = ? AND owner_id = ? "
            "ORDER BY id DESC",
            (ws_id, user["id"]),
        ).fetchall()
    return [dict(r) for r in rows]


@api.post("/workspaces/{ws_id}/chats", status_code=201)
def create_chat(ws_id: int, body: ChatIn, user=Depends(current_user)):
    title = (body.title or "").strip() or "New chat"
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        chat_id = conn.execute(
            "INSERT INTO chats (workspace_id, owner_id, title, created_at) VALUES (?, ?, ?, ?)",
            (ws_id, user["id"], title, now()),
        ).lastrowid
    return {"id": chat_id, "title": title}


@api.get("/chats/{chat_id}/messages")
def list_messages(chat_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        require_own_chat(conn, user["id"], chat_id)
        rows = conn.execute(
            "SELECT id, role, content, created_at FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)
        ).fetchall()
    return [dict(r) for r in rows]


@api.post("/chats/{chat_id}/messages")
def send_message(chat_id: int, body: MessageIn, user=Depends(current_user)):
    """Sync def: FastAPI runs it in a thread pool, so the blocking LLM call is fine."""
    question = body.content.strip()
    with get_conn() as conn:
        chat = require_own_chat(conn, user["id"], chat_id)
        history = [
            {"role": r["role"], "content": r["content"]}
            for r in conn.execute("SELECT role, content FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,))
        ]

    try:
        answer, ctx = chat_reply(chat["workspace_id"], history, question)
    except LLMError as e:
        # Nothing is saved, so the user can simply retry the same question.
        raise HTTPException(502, str(e))

    with get_conn() as conn:
        created = now()
        user_msg = conn.execute(
            "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, 'user', ?, ?)",
            (chat_id, question, created),
        ).lastrowid
        bot_msg = conn.execute(
            "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, 'assistant', ?, ?)",
            (chat_id, answer, created),
        ).lastrowid
        if not history and chat["title"] == "New chat":
            conn.execute("UPDATE chats SET title = ? WHERE id = ?", (question[:60], chat_id))
    return {
        "messages": [
            {"id": user_msg, "role": "user", "content": question, "created_at": created},
            {"id": bot_msg, "role": "assistant", "content": answer, "created_at": created},
        ],
        "documents_used": ctx.included,
        "documents_left_out": ctx.excluded,
    }


# --- reports ------------------------------------------------------------------------

class ReportIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)


REPORT_COLUMNS = (
    "r.id, r.prompt, r.status, r.error, r.created_at, r.finished_at, "
    "u.name AS created_by, (r.pdf_path IS NOT NULL) AS has_pdf"
)


@api.post("/workspaces/{ws_id}/reports", status_code=202)
def create_report(ws_id: int, body: ReportIn, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        run_id = conn.execute(
            "INSERT INTO report_runs (workspace_id, created_by, prompt, created_at) VALUES (?, ?, ?, ?)",
            (ws_id, user["id"], body.prompt.strip(), now()),
        ).lastrowid
        worker.enqueue(conn, "report", run_id)
        row = conn.execute(
            f"SELECT {REPORT_COLUMNS} FROM report_runs r JOIN users u ON u.id = r.created_by WHERE r.id = ?",
            (run_id,),
        ).fetchone()
    return dict(row)


@api.get("/workspaces/{ws_id}/reports")
def list_reports(ws_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        require_member(conn, user["id"], ws_id)
        rows = conn.execute(
            f"SELECT {REPORT_COLUMNS} FROM report_runs r JOIN users u ON u.id = r.created_by "
            "WHERE r.workspace_id = ? ORDER BY r.id DESC",
            (ws_id,),
        ).fetchall()
    return [dict(r) for r in rows]


@api.get("/reports/{run_id}/pdf")
def download_report(run_id: int, user=Depends(current_user)):
    with get_conn() as conn:
        run = conn.execute("SELECT workspace_id, pdf_path FROM report_runs WHERE id = ?", (run_id,)).fetchone()
        if run is None:
            raise HTTPException(404, "Report not found")
        require_member(conn, user["id"], run["workspace_id"])
    if not run["pdf_path"] or not Path(run["pdf_path"]).exists():
        raise HTTPException(404, "PDF is not ready")
    return FileResponse(run["pdf_path"], media_type="application/pdf", filename=f"report-{run_id}.pdf")


@api.get("/health")
def health():
    return {"ok": True}


app.include_router(api)
