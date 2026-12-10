"""Settings, read once from environment variables (and an optional backend/.env file)."""

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", BACKEND_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
REPORT_DIR = DATA_DIR / "reports"
DB_PATH = DATA_DIR / "app.db"

LLM_MODEL = os.getenv("LLM_MODEL", "claude-haiku-5-5")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per file (SPEC §2)
ALLOWED_EXTENSIONS = {".pdf", ".pptx", ".xlsx", ".xls"}

# SPEC §6: documents are assumed to be one page; anything longer is truncated.
MAX_DOC_CHARS = 50_000
# SPEC §7: ~100K tokens of document context (~4 chars per token).
MAX_CONTEXT_CHARS = 400_000

# How many times a background job is tried before it is marked failed.
MAX_JOB_ATTEMPTS = 2

# Unicode TTF fonts for the PDF report. fpdf2's built-in fonts only cover Latin-1,
# so without these the report falls back to Helvetica and replaces other characters.
PDF_FONT_DIR = Path(os.getenv("PDF_FONT_DIR", "/System/Library/Fonts/Supplemental"))
PDF_FONT_FILES = {
    "": "Arial.ttf",
    "B": "Arial Bold.ttf",
    "I": "Arial Italic.ttf",
    "BI": "Arial Bold Italic.ttf",
}
PDF_FALLBACK_FONT = "Arial Unicode.ttf"

for d in (UPLOAD_DIR, REPORT_DIR):
    d.mkdir(parents=True, exist_ok=True)
