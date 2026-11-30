"""Fetching and text extraction for web pages and PDFs.

Two sources of truth, deliberately kept separate:
 - `fetch_url` / `read_local_file` get you *raw extracted text* and tell you
   whether a PDF had a usable text layer at all (a scanned PDF with no text
   layer is a hard blocker — see `CitationRegime.SCANNED_NO_TEXT_LAYER` — no
   amount of retrying or URL-guessing fixes it; it needs OCR).
 - `chunk_text` splits that text into LLM-sized pieces for `extract.agent`,
   because a long reference-heavy report can easily exceed a single request's
   practical context budget, and a document's reference section is often
   near the *end* of the document, not the start.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

DEFAULT_CHUNK_CHARS = 90_000
DEFAULT_TIMEOUT = 60.0
USER_AGENT = (
    "greylit-toolkit/0.1 (+https://github.com/; research citation-extraction tool; "
    "see README for contact)"
)


@dataclass
class FetchedDocument:
    url_or_path: str
    text: str
    is_pdf: bool
    has_text_layer: bool  # False only means true for PDFs: no extractable text found
    total_chars: int


def _extract_pdf_text(data: bytes) -> tuple[str, bool]:
    """Returns (text, has_text_layer). Requires pdfplumber."""
    import pdfplumber

    pages_text: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            t = page.extract_text() or ""
            pages_text.append(t)
    text = "\n\n".join(pages_text).strip()
    return text, bool(text)


def _extract_html_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    text = soup.get_text("\n")
    # collapse excessive blank lines
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines)


def fetch_url(url: str, timeout: float = DEFAULT_TIMEOUT) -> FetchedDocument:
    """Fetch a URL and extract its text. Detects PDF vs HTML by content-type
    (falling back to the URL's extension if the server doesn't send one)."""
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as client:
        resp = client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        is_pdf = "application/pdf" in content_type or url.lower().endswith(".pdf")
        if is_pdf:
            text, has_text_layer = _extract_pdf_text(resp.content)
        else:
            text = _extract_html_text(resp.text)
            has_text_layer = True
    return FetchedDocument(
        url_or_path=url, text=text, is_pdf=is_pdf, has_text_layer=has_text_layer, total_chars=len(text)
    )


def read_local_file(path: str | Path) -> FetchedDocument:
    """Read a local PDF or HTML/text file (useful when a publisher blocks
    automated downloads and you've saved the file manually, or when a
    researcher just has the PDF on disk already)."""
    p = Path(path)
    data = p.read_bytes()
    is_pdf = p.suffix.lower() == ".pdf"
    if is_pdf:
        text, has_text_layer = _extract_pdf_text(data)
    else:
        raw = data.decode("utf-8", errors="replace")
        text = _extract_html_text(raw) if "<html" in raw.lower()[:2000] else raw
        has_text_layer = True
    return FetchedDocument(url_or_path=str(p), text=text, is_pdf=is_pdf, has_text_layer=has_text_layer, total_chars=len(text))


def chunk_text(text: str, chunk_chars: int = DEFAULT_CHUNK_CHARS) -> list[tuple[int, int, str]]:
    """Split text into (start, end, chunk) tuples of at most `chunk_chars`
    characters. Splits on paragraph breaks near the boundary where possible,
    so a citation entry isn't severed mid-line."""
    total = len(text)
    if total <= chunk_chars:
        return [(0, total, text)]

    chunks: list[tuple[int, int, str]] = []
    start = 0
    while start < total:
        end = min(start + chunk_chars, total)
        if end < total:
            # back off to the nearest paragraph break within the last 2000 chars
            window_start = max(end - 2000, start)
            break_at = text.rfind("\n\n", window_start, end)
            if break_at != -1 and break_at > start:
                end = break_at
        chunks.append((start, end, text[start:end]))
        start = end
    return chunks


def likely_reference_section_offset(text: str, toc_page_hint: int | None, total_pages: int | None) -> int:
    """Rough heuristic for jumping near a long document's reference section
    instead of paging through it sequentially, when you know (e.g. from a
    table of contents) roughly what page the references start on.

    This is a convenience, not a guarantee — always chunk forward from the
    returned offset rather than assuming it lands exactly on the first entry.
    """
    if not toc_page_hint or not total_pages:
        return 0
    fraction = max(0.0, min(1.0, (toc_page_hint - 1) / total_pages))
    return int(fraction * len(text))
