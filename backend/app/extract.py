"""Document text extraction with Microsoft MarkItDown (SPEC §6).

MVP assumption: every document is one page of text, so the whole file becomes one
Markdown string. Keep the interface narrow so it can grow into page-level chunking."""

from dataclasses import dataclass
from pathlib import Path

from markitdown import MarkItDown

from .config import MAX_DOC_CHARS

_md = MarkItDown()  # no LLM/OCR plugins: text only


@dataclass
class Extracted:
    text: str
    warning: str | None = None


def extract(path: str | Path) -> Extracted:
    text = (_md.convert(str(path)).text_content or "").strip()
    if not text:
        return Extracted(text="", warning="No extractable text (images and scans are not supported yet)")
    if len(text) > MAX_DOC_CHARS:
        return Extracted(
            text=text[:MAX_DOC_CHARS],
            warning=f"Truncated to the first {MAX_DOC_CHARS:,} characters (MVP assumes one-page documents)",
        )
    return Extracted(text=text)
