"""Offline verification for the local-embeddings + OCR + multiformat changes.

Runs with NO server and NO Gemini calls. Uses an isolated temp DATA_DIR so it
can't touch (or get locked by) a running dev instance.

    python scripts/verify_changes.py
"""
import io
import os
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # import app.* from project root

# Isolated data dir + local embeddings — set BEFORE importing app.* (config reads
# these at import time). CHAT stays "fake" so nothing reaches out to an LLM API.
_TMP = Path(tempfile.gettempdir()) / f"aura_verify_{uuid.uuid4().hex[:8]}"
os.environ["DATA_DIR"] = str(_TMP)
os.environ["EMBED_PROVIDER"] = "local"
os.environ["CHAT_PROVIDER"] = "fake"

import fitz  # PyMuPDF
from PIL import Image, ImageDraw

from app import config, db, ingest, llm, parsers, retrieval, vectorstore  # noqa: E402

PASS, FAIL = "  [PASS]", "  [FAIL]"
_failures = []


def check(label, cond):
    print((PASS if cond else FAIL), label)
    if not cond:
        _failures.append(label)


# ---------- fixtures ----------

def text_image_png(text="OCR CODEWORD GRYPHON-77 reads fine.") -> bytes:
    img = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(img).text((20, 80), text, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_text_pdf(path):
    doc = fitz.open()
    for n in range(3):
        page = doc.new_page()
        page.insert_text((72, 96), f"Digital page {n + 1}. The marker is ZEBRA-{n}.")
    doc.save(str(path)); doc.close()


def make_scanned_pdf(path):
    """A PDF whose only content is an image of text — no selectable text layer."""
    png = text_image_png("Scanned line: the hidden word is LANTERN-9.")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(fitz.Rect(40, 40, 560, 180), stream=png)
    doc.save(str(path)); doc.close()


def make_docx(path):
    import docx
    d = docx.Document()
    d.add_heading("Quarterly Report", 0)
    d.add_paragraph("Revenue grew. The Word marker is FALCON-3.")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text = "Region"; t.rows[0].cells[1].text = "East"
    d.save(str(path))


def make_pptx(path):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    for i in range(2):
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        box.text_frame.text = f"Slide {i + 1}: the deck marker is ORCA-{i}."
    prs.save(str(path))


def main():
    print("\n== 1. config wiring ==")
    check(f"EMBED_PROVIDER == local (got {config.EMBED_PROVIDER})", config.EMBED_PROVIDER == "local")
    check(f"EMBED_DIM == 384 (got {config.EMBED_DIM})", config.EMBED_DIM == 384)
    check(f"collection == aura_local_384 (got {config.QDRANT_COLLECTION})",
          config.QDRANT_COLLECTION == "aura_local_384")
    check("OCR enabled by default", config.OCR_ENABLED is True)
    check("new extensions allowed (.docx/.pptx/.png)",
          {".docx", ".pptx", ".png"} <= config.ALLOWED_EXTENSIONS)

    print("\n== 2. local embeddings (in-process, no API) ==")
    doc_vecs = llm.embed_texts(["hello world", "second passage"], task="document")
    q_vec = llm.embed_texts(["a question"], task="query")[0]
    check(f"document batch returns 2 vectors of dim {config.EMBED_DIM}",
          len(doc_vecs) == 2 and len(doc_vecs[0]) == config.EMBED_DIM)
    check(f"query vector dim == {config.EMBED_DIM}", len(q_vec) == config.EMBED_DIM)
    check("vectors are plain floats (json-serializable)", isinstance(doc_vecs[0][0], float))

    print("\n== 3. parsers (multiformat) ==")
    d = Path(tempfile.mkdtemp())
    make_text_pdf(d / "t.pdf"); make_scanned_pdf(d / "scan.pdf")
    make_docx(d / "r.docx"); make_pptx(d / "deck.pptx")
    (d / "notes.txt").write_text("Plain text marker: BADGER-1.\n" * 5, encoding="utf-8")

    pdf_pages, pdf_meta = parsers.extract_pages(d / "t.pdf")
    check("PDF: 3 pages, no OCR needed", len(pdf_pages) == 3 and pdf_meta["ocr_pages"] == 0)
    check("PDF: text extracted", "ZEBRA-0" in pdf_pages[0])

    dx_pages, _ = parsers.extract_pages(d / "r.docx")
    check("DOCX: paragraph text", any("FALCON-3" in p for p in dx_pages))
    check("DOCX: table cell text", any("East" in p for p in dx_pages))

    pptx_pages, _ = parsers.extract_pages(d / "deck.pptx")
    check("PPTX: one page per slide (2)", len(pptx_pages) == 2)
    check("PPTX: slide text", "ORCA-0" in pptx_pages[0])

    txt_pages, _ = parsers.extract_pages(d / "notes.txt")
    check("TXT: text extracted", any("BADGER-1" in p for p in txt_pages))

    print("\n== 4. OCR (rapidocr, no system install) ==")
    img_pages, img_meta = parsers.extract_pages(io_png_path(d, text_image_png()))
    check("Image OCR read the codeword", any("GRYPHON" in p.upper() for p in img_pages))
    check("Image counted as 1 OCR page", img_meta["ocr_pages"] == 1)

    scan_pages, scan_meta = parsers.extract_pages(d / "scan.pdf")
    check("Scanned PDF: OCR fallback fired", scan_meta["ocr_pages"] >= 1)
    check("Scanned PDF: OCR text recovered", any("LANTERN" in p.upper() for p in scan_pages))

    print("\n== 5. full pipeline: parse -> chunk -> embed -> index -> retrieve ==")
    db.init()
    owner = "verifyuser0000000"
    doc_id = db.create_doc("report.pptx", 1234, "shaverify", "private", owner)
    ingest.run_pipeline(doc_id, d / "deck.pptx", "report.pptx", 1234, "shaverify", "private", owner)
    row = db.get_doc(doc_id)
    check(f"doc status == ready (got {row['status']}: {row['error'][:60]})", row["status"] == "ready")
    check("vectors landed in Qdrant", vectorstore.count() >= 1)
    hits = retrieval.hybrid_search("what is the deck marker", "vault", owner)
    check("retrieval returns a hit", len(hits) >= 1)
    check("retrieved chunk carries a page number", bool(hits and hits[0].get("page")))

    print(f"\n{'ALL CHECKS PASSED' if not _failures else 'FAILURES: ' + ', '.join(_failures)}")
    return 0 if not _failures else 1


def io_png_path(d, png_bytes):
    p = d / "scan.png"
    p.write_bytes(png_bytes)
    return p


if __name__ == "__main__":
    raise SystemExit(main())
