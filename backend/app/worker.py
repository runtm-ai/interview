"""In-process background worker polling the `jobs` table.

Job types:
  extract  file on disk -> MarkItDown text -> documents.content_md
  report   all workspace documents -> one Claude call -> Markdown -> PDF

Handlers are safe to run twice (they overwrite their outputs), so a job interrupted by
a restart can simply run again. Moving to SQS/Redis later only changes enqueue() and
_claim(); the handlers stay the same."""

import logging
import threading
import traceback

from .config import MAX_JOB_ATTEMPTS, REPORT_DIR
from .db import get_conn, now
from .extract import extract
from .llm import LLMError, write_report
from .pdf import render_pdf

log = logging.getLogger("worker")
POLL_SECONDS = 1.0


def enqueue(conn, job_type: str, ref_id: int) -> None:
    """Call inside the same transaction that creates the document/report row."""
    conn.execute(
        "INSERT INTO jobs (type, ref_id, created_at) VALUES (?, ?, ?)", (job_type, ref_id, now())
    )


def _claim():
    # One statement, so the API thread can't see a half-claimed job.
    with get_conn() as conn:
        return conn.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1 "
            "WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1) "
            "RETURNING id, type, ref_id, attempts"
        ).fetchone()


# --- handlers ---------------------------------------------------------------------

def _run_extract(doc_id: int) -> None:
    with get_conn() as conn:
        doc = conn.execute("SELECT path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        conn.execute("UPDATE documents SET status = 'processing', error = NULL WHERE id = ?", (doc_id,))
    result = extract(doc["path"])
    with get_conn() as conn:
        conn.execute(
            "UPDATE documents SET status = 'ready', content_md = ?, warning = ? WHERE id = ?",
            (result.text, result.warning, doc_id),
        )


def _run_report(run_id: int) -> None:
    with get_conn() as conn:
        run = conn.execute("SELECT workspace_id, prompt FROM report_runs WHERE id = ?", (run_id,)).fetchone()
        conn.execute("UPDATE report_runs SET status = 'running', error = NULL WHERE id = ?", (run_id,))

    report_md, _ = write_report(run["workspace_id"], run["prompt"])
    # Save the Markdown first so the content survives a PDF rendering failure.
    with get_conn() as conn:
        conn.execute("UPDATE report_runs SET report_md = ? WHERE id = ?", (report_md, run_id))

    pdf_path = REPORT_DIR / f"report-{run_id}.pdf"
    render_pdf(report_md, pdf_path)
    with get_conn() as conn:
        conn.execute(
            "UPDATE report_runs SET status = 'done', pdf_path = ?, finished_at = ? WHERE id = ?",
            (str(pdf_path), now(), run_id),
        )


HANDLERS = {"extract": _run_extract, "report": _run_report}


def _user_error(job_type: str, exc: Exception) -> str:
    if isinstance(exc, LLMError):
        return str(exc)
    if job_type == "extract":
        return f"Could not read this file ({type(exc).__name__}). It may be corrupt or password-protected."
    return f"Report generation failed ({type(exc).__name__}: {exc})"


def _fail(job, exc: Exception) -> None:
    # LLM errors already went through the SDK's own retries; retrying them again here
    # just doubles the wait, so only unexpected errors get another attempt.
    retry = job["attempts"] < MAX_JOB_ATTEMPTS and not isinstance(exc, LLMError)
    message = _user_error(job["type"], exc)
    with get_conn() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, error = ? WHERE id = ?",
            ("queued" if retry else "failed", message, job["id"]),
        )
        if retry:
            return
        if job["type"] == "extract":
            conn.execute(
                "UPDATE documents SET status = 'failed', error = ? WHERE id = ?", (message, job["ref_id"])
            )
        else:
            conn.execute(
                "UPDATE report_runs SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                (message, now(), job["ref_id"]),
            )


def _loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            job = _claim()
        except Exception:
            log.exception("could not claim a job")
            stop.wait(POLL_SECONDS)
            continue
        if job is None:
            stop.wait(POLL_SECONDS)
            continue
        log.info("job %s: %s #%s (attempt %s)", job["id"], job["type"], job["ref_id"], job["attempts"])
        try:
            HANDLERS[job["type"]](job["ref_id"])
            with get_conn() as conn:
                conn.execute("UPDATE jobs SET status = 'done', error = NULL WHERE id = ?", (job["id"],))
        except Exception as exc:
            log.warning("job %s failed: %s", job["id"], traceback.format_exc())
            _fail(job, exc)


def start() -> tuple[threading.Thread, threading.Event]:
    # Jobs left 'running' by a crash or restart go back to the queue.
    with get_conn() as conn:
        conn.execute("UPDATE jobs SET status = 'queued' WHERE status = 'running'")
    stop = threading.Event()
    thread = threading.Thread(target=_loop, args=(stop,), name="job-worker", daemon=True)
    thread.start()
    return thread, stop
