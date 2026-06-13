"""Multi-format text extraction: PDF (with OCR fallback for scanned pages),
Word (.docx), PowerPoint (.pptx), plain text / markdown, and standalone images
(OCR).

Every parser returns a list of "pages" (``list[str]``) so the rest of the
pipeline — chunk → embed → index — stays format-agnostic and every chunk keeps a
page-level citation. Formats without real pages (docx/txt) are paginated by
character count so citations still point somewhere meaningful; PowerPoint maps
one slide → one page.

Heavy/optional dependencies (fitz, the OCR engine, python-docx, python-pptx) are
imported lazily so a plain-text upload never loads an OCR model.
"""
from pathlib import Path

from . import config

# A page whose extracted text is shorter than this is treated as "empty"
# (and, for PDFs, becomes an OCR candidate).
_MIN_PAGE_CHARS = 20
# Pseudo-page size for page-less formats (docx/txt) — roughly one printed page.
_PSEUDO_PAGE_CHARS = 3000


class ParseError(Exception):
    """Unsupported file or nothing extractable — message is shown to the user."""


def extract_pages(path, *, ocr_enabled=True, on_progress=None):
    """Extract text from a document.

    Returns ``(pages, meta)`` where ``pages`` is ``list[str]`` (one per
    page/slide/pseudo-page) and ``meta`` is ``{"kind": str, "ocr_pages": int}``.
    ``on_progress(done, total, note)`` is called during the slow stages (PDF
    pages, OCR, slides). Raises ``ParseError`` on an unreadable/unsupported file.
    """
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _extract_pdf(path, ocr_enabled, on_progress)
    if ext == ".docx":
        return _extract_docx(path, on_progress)
    if ext == ".pptx":
        return _extract_pptx(path, on_progress)
    if ext in (".txt", ".md", ".markdown"):
        return _extract_text(path)
    if ext in (".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"):
        return _extract_image(path, ocr_enabled)
    raise ParseError(f"Unsupported file type: {ext}")


# ---------------- PDF (with OCR fallback) ----------------

def _extract_pdf(path, ocr_enabled, on_progress):
    import fitz  # PyMuPDF

    pdf = fitz.open(str(path))
    total = pdf.page_count or 1
    pages, textless, ocr_pages = [], 0, 0
    for i in range(total):
        page = pdf.load_page(i)
        text = page.get_text("text")
        if len(text.strip()) < _MIN_PAGE_CHARS:
            ocr_text = _ocr_image(_render_page(page)) if ocr_enabled else ""
            if len(ocr_text.strip()) >= _MIN_PAGE_CHARS:
                text = ocr_text
                ocr_pages += 1
                if on_progress:
                    on_progress(i + 1, total, f"OCR page {i + 1:,}/{total:,} (slower)")
            else:
                textless += 1
        pages.append(text)
        if on_progress and ((i + 1) % 10 == 0 or i + 1 == total):
            on_progress(i + 1, total, f"page {i + 1:,}/{total:,}")
    pdf.close()

    if not ocr_enabled and total and textless / total > 0.8:
        raise ParseError(
            "This looks like a scanned/image PDF — almost no selectable text. "
            "Turn on OCR (set OCR_ENABLED=1) to read it."
        )
    return pages, {"kind": "pdf", "ocr_pages": ocr_pages}


def _render_page(page):
    """Rasterize a PDF page to PNG bytes for OCR (the OCR engine decodes these
    reliably across platforms — no numpy/colorspace juggling needed)."""
    return page.get_pixmap(dpi=config.OCR_DPI).tobytes("png")


# ---------------- Word (.docx) ----------------

def _extract_docx(path, on_progress):
    import docx  # python-docx

    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs if p.text and p.text.strip()]
    for table in document.tables:  # real content often hides in tables
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    if on_progress:
        on_progress(1, 1, "reading document")
    pages = _paginate("\n".join(parts))
    if not pages:
        raise ParseError("No readable text found in this Word document.")
    return pages, {"kind": "docx", "ocr_pages": 0}


# ---------------- PowerPoint (.pptx) — one slide per page ----------------

def _extract_pptx(path, on_progress):
    from pptx import Presentation

    prs = Presentation(str(path))
    slides = list(prs.slides)
    total = len(slides) or 1
    pages = []
    for i, slide in enumerate(slides):
        bits = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    line = "".join(run.text for run in para.runs).strip()
                    if line:
                        bits.append(line)
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        bits.append(" | ".join(cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:  # speaker notes
            note = slide.notes_slide.notes_text_frame.text.strip()
            if note:
                bits.append("Notes: " + note)
        pages.append("\n".join(bits))
        if on_progress and ((i + 1) % 5 == 0 or i + 1 == total):
            on_progress(i + 1, total, f"slide {i + 1}/{total}")
    if not any(p.strip() for p in pages):
        raise ParseError("No readable text found in this presentation.")
    return pages, {"kind": "pptx", "ocr_pages": 0}


# ---------------- Plain text / Markdown ----------------

def _extract_text(path):
    text = Path(path).read_bytes().decode("utf-8", errors="replace")
    pages = _paginate(text)
    if not pages:
        raise ParseError("This file appears to be empty.")
    return pages, {"kind": "text", "ocr_pages": 0}


# ---------------- Standalone image (OCR) ----------------

def _extract_image(path, ocr_enabled):
    if not ocr_enabled:
        raise ParseError("OCR is disabled, so image files can't be read (set OCR_ENABLED=1).")
    text = _ocr_image(str(path))
    if len(text.strip()) < _MIN_PAGE_CHARS:
        raise ParseError("OCR couldn't read any text from this image.")
    return [text], {"kind": "image", "ocr_pages": 1}


# ---------------- OCR engine (lazy, shared) ----------------

_OCR_ENGINE = None


def _ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_image(img) -> str:
    """OCR an image (PNG bytes / file path) → extracted text. Never raises — a
    failed page just yields no text rather than killing the whole document."""
    try:
        result, _ = _ocr_engine()(img)
    except Exception as e:  # noqa: BLE001 — OCR failure must not abort ingestion
        print(f"[aura] OCR failed on a page: {e}")
        return ""
    if not result:
        return ""
    return "\n".join(line[1] for line in result if len(line) > 1)


# ---------------- helpers ----------------

def _paginate(text: str) -> list[str]:
    """Split a long, page-less document into ~page-sized blocks on line
    boundaries so chunk citations still reference a sensible 'page'."""
    text = text.strip()
    if not text:
        return []
    pages, buf, size = [], [], 0
    for line in text.split("\n"):
        buf.append(line)
        size += len(line) + 1
        if size >= _PSEUDO_PAGE_CHARS:
            pages.append("\n".join(buf))
            buf, size = [], 0
    if buf:
        pages.append("\n".join(buf))
    return pages
