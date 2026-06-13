"""End-to-end smoke test against a running AuraRAG server.

Usage: python scripts/smoke_test.py [base_url]
Works with any provider config, including CHAT_PROVIDER=fake / EMBED_PROVIDER=fake.
"""
import json
import sys
import tempfile
from pathlib import Path

import fitz
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

FACTS = (
    "AuraRAG is a retrieval augmented generation system built by Venka. "
    "The maximum upload size in AuraRAG is 200 megabytes. "
    "AuraRAG stores embeddings in Qdrant and uses hybrid BM25 plus vector retrieval. "
    "The secret codeword for the smoke test is PLUM-LANTERN-42."
)


def make_pdf(path: Path):
    doc = fitz.open()
    for page_no in range(2):
        page = doc.new_page()
        page.insert_text((72, 96), f"AuraRAG smoke test document, page {page_no + 1}.")
        page.insert_textbox(fitz.Rect(72, 130, 520, 700), FACTS * 3, fontsize=11)
    doc.save(str(path))
    doc.close()


def main():
    ok = True
    pdf_path = Path(tempfile.gettempdir()) / "aura_smoke.pdf"
    make_pdf(pdf_path)

    client = httpx.Client(base_url=BASE, timeout=60)

    r = client.get("/api/session")
    assert r.status_code == 200, r.text
    print("[1/6] session cookie OK")

    with open(pdf_path, "rb") as f:
        r = client.post("/api/upload", files={"file": ("smoke.pdf", f, "application/pdf")},
                        data={"scope": "private"})
    assert r.status_code == 200, f"upload failed: {r.status_code} {r.text}"
    doc_id = r.json()["doc_id"]
    print(f"[2/6] uploaded, doc_id={doc_id} duplicate={r.json()['duplicate']}")

    final = None
    with client.stream("GET", f"/api/upload/{doc_id}/progress", timeout=180) as resp:
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            p = json.loads(line[6:])
            print(f"      progress: {p.get('stage'):<10} {p.get('pct', 0):>3}%  {p.get('detail', '')}")
            if p.get("status") in ("ready", "error"):
                final = p
                break
    assert final and final["status"] == "ready", f"ingestion failed: {final}"
    print("[3/6] ingestion pipeline OK")

    files = client.get("/api/files?zone=vault").json()
    assert any(f["id"] == doc_id and f["status"] == "ready" for f in files), files
    print(f"[4/6] vault listing OK ({len(files)} file(s))")

    answer, sources, got_done = "", [], False
    with client.stream("POST", "/api/chat", json={
        "question": "What is the secret codeword in the smoke test document?",
        "mode": "vault", "include_public": False,
    }, timeout=180) as resp:
        assert resp.status_code == 200, resp.read()
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            if ev["type"] == "sources":
                sources = ev["sources"]
            elif ev["type"] == "token":
                answer += ev["text"]
            elif ev["type"] == "error":
                raise AssertionError(f"chat error: {ev['message']}")
            elif ev["type"] == "done":
                got_done = True
    assert got_done and answer.strip(), "no streamed answer"
    assert sources, "no sources returned"
    print(f"[5/6] chat OK — {len(sources)} sources, answer: {answer[:110]!r}")

    s = client.get("/api/stats").json()
    assert s["docs"] >= 1 and s["questions"] >= 1, s
    print(f"[6/6] stats OK — {s}")

    print("\nSMOKE TEST PASSED" if ok else "FAILED")


if __name__ == "__main__":
    main()
