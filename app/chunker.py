"""Boundary-aware text splitter (no langchain — ~40 lines is all this needs).

Splits text into chunks of ~`size` characters, preferring to break at paragraph,
line, sentence, or word boundaries (in that order), with `overlap` characters of
context carried between consecutive chunks.
"""

_SEPARATORS = ("\n\n", "\n", ". ", " ")


def split_text(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]

    chunks = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            window = text[start:end]
            for sep in _SEPARATORS:
                cut = window.rfind(sep)
                # only accept a boundary in the back half, so chunks stay near `size`
                if cut > size // 2:
                    end = start + cut + len(sep)
                    break
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks
