"""Markdown report -> PDF (SPEC §8): markdown -> HTML -> fpdf2.write_html."""

from pathlib import Path

import markdown
from fpdf import FPDF

from .config import PDF_FALLBACK_FONT, PDF_FONT_DIR, PDF_FONT_FILES

FONT = "ReportFont"


def _setup_fonts(pdf: FPDF) -> bool:
    """Register a Unicode TTF family. Returns False if the fonts aren't available."""
    files = {style: PDF_FONT_DIR / name for style, name in PDF_FONT_FILES.items()}
    if not all(f.exists() for f in files.values()):
        return False
    for style, f in files.items():
        pdf.add_font(FONT, style=style, fname=str(f))
    # Wider coverage (symbols, CJK) for characters the main font lacks.
    fallback = PDF_FONT_DIR / PDF_FALLBACK_FONT
    if fallback.exists():
        pdf.add_font("ReportFallback", fname=str(fallback))
        pdf.set_fallback_fonts(["ReportFallback"])
    return True


def _latin1(text: str) -> str:
    """Fallback for the built-in fonts: swap common typography, drop anything else."""
    for a, b in {"–": "-", "—": "-", "‘": "'", "’": "'",
                 "“": '"', "”": '"', "•": "*", "…": "..."}.items():
        text = text.replace(a, b)
    return text.encode("latin-1", "replace").decode("latin-1")


def render_pdf(report_md: str, out_path: Path) -> None:
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 18, 18)
    pdf.set_auto_page_break(auto=True, margin=18)
    unicode_ok = _setup_fonts(pdf)
    family = FONT if unicode_ok else "Helvetica"
    if not unicode_ok:
        report_md = _latin1(report_md)

    pdf.add_page()
    pdf.set_font(family, size=11)
    html = markdown.markdown(report_md, extensions=["tables", "sane_lists"])
    pdf.write_html(html, font_family=family, pre_code_font=family)
    pdf.output(str(out_path))
