"""LLM-driven citation extraction orchestration.

This is the standalone (non-Claude-Code) path: it calls the Anthropic API
directly, handles chunking/pagination for long documents itself, and parses
each response into `greylit.models.Citation` records. If you're running
inside Claude Code, the `.claude/skills/extract-citations` skill in this repo
does the equivalent job using Claude Code's own fetching/agentic loop instead
— use whichever fits your environment; the prompts and the underlying method
(docs/METHOD.md) are the same either way.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from tenacity import retry, stop_after_attempt, wait_exponential

from greylit.extract.fetch import FetchedDocument, chunk_text, fetch_url
from greylit.extract.prompts import (
    SYSTEM_PROMPT,
    continuation_prompt,
    extraction_prompt,
    href_extraction_prompt,
)
from greylit.models import (
    Citation,
    CitationRegime,
    ExtractionLogEntry,
    ExtractionStatus,
)

logger = logging.getLogger(__name__)

MAX_CHUNKS_DEFAULT = 12  # safety cap so a pathological document can't loop forever
DEFAULT_MODEL = "claude-sonnet-4-5-20250929"


@dataclass
class ExtractionResult:
    log_entry: ExtractionLogEntry
    citations: list[Citation] = field(default_factory=list)


def _get_client():
    try:
        import anthropic
    except ImportError as e:
        raise ImportError(
            "The 'anthropic' package is required for greylit.extract.agent. "
            "Install it with `pip install anthropic`, and set ANTHROPIC_API_KEY."
        ) from e
    return anthropic.Anthropic()


def _json_array_from_response(text: str) -> list[dict]:
    """Pull the JSON array out of a model response that may also contain the
    REGIME:/TOTAL_VISIBLE:/CONTINUES: header lines and/or markdown fences."""
    # strip a fenced code block if present
    fence_match = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
    candidate = fence_match.group(1) if fence_match else None
    if candidate is None:
        # fall back to the first '[' to the last ']' in the text
        start = text.find("[")
        end = text.rfind("]")
        candidate = text[start : end + 1] if start != -1 and end != -1 and end > start else "[]"
    try:
        data = json.loads(candidate)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        logger.warning("Failed to parse JSON array from model response; returning no entries for this chunk.")
    return []


def _parse_header(text: str, key: str, default: str = "") -> str:
    m = re.search(rf"^{key}:\s*(.+)$", text, re.MULTILINE | re.IGNORECASE)
    return m.group(1).strip() if m else default


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=2, min=2, max=30))
def _call_model(client, model: str, prompt: str, max_tokens: int = 8000) -> str:
    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in resp.content if hasattr(block, "text"))


def resolve_pdf_href(landing_page_text: str, model: str = DEFAULT_MODEL) -> str | None:
    """Ask the model to read the literal PDF href off a landing page's
    extracted text, for publishers (e.g. GovAI) whose PDF slug doesn't
    reliably match a guessable pattern. Returns None if nothing found."""
    client = _get_client()
    response = _call_model(client, model, href_extraction_prompt(landing_page_text), max_tokens=500)
    url_match = re.search(r"https?://\S+\.pdf\b", response)
    return url_match.group(0) if url_match else None


def extract_citations(
    url: str,
    *,
    doc_title: str,
    doc_kind: str = "report",
    model: str = DEFAULT_MODEL,
    max_chunks: int = MAX_CHUNKS_DEFAULT,
    source_type: str | None = None,
    publisher: str | None = None,
    source_record_url: str | None = None,
) -> ExtractionResult:
    """Fetch a document and extract its full citation list.

    This is the single entry point most callers want. For local files use
    `extract_citations_from_document` with a `FetchedDocument` from
    `greylit.extract.fetch.read_local_file` instead.
    """
    doc = fetch_url(url)
    return extract_citations_from_document(
        doc,
        doc_title=doc_title,
        doc_kind=doc_kind,
        model=model,
        max_chunks=max_chunks,
        source_type=source_type,
        publisher=publisher,
        source_record_url=source_record_url,
    )


def extract_citations_from_document(
    doc: FetchedDocument,
    *,
    doc_title: str,
    doc_kind: str = "report",
    model: str = DEFAULT_MODEL,
    max_chunks: int = MAX_CHUNKS_DEFAULT,
    source_type: str | None = None,
    publisher: str | None = None,
    source_record_url: str | None = None,
) -> ExtractionResult:
    if doc.is_pdf and not doc.has_text_layer:
        return ExtractionResult(
            log_entry=ExtractionLogEntry(
                doc_title=doc_title,
                source_type=source_type,
                publisher=publisher,
                url_used=doc.url_or_path,
                source_record_url=source_record_url,
                extraction_method="none (scanned PDF)",
                citation_regime=CitationRegime.SCANNED_NO_TEXT_LAYER,
                citations_extracted=0,
                status=ExtractionStatus.BLOCKED,
                notes=(
                    "PDF has no extractable text layer (scanned/image-only). "
                    "Needs OCR (e.g. `ocrmypdf`) on a locally retrieved copy, "
                    "or a text version supplied directly — not fixable by "
                    "re-fetching or trying a different URL."
                ),
            ),
            citations=[],
        )

    client = _get_client()
    chunks = chunk_text(doc.text)
    all_citations: list[Citation] = []
    regime = CitationRegime.UNKNOWN
    last_entry_desc = ""
    calls_made = 0

    for i, (start, end, chunk) in enumerate(chunks[:max_chunks]):
        if i == 0:
            prompt = extraction_prompt(chunk, doc_kind, start, end, doc.total_chars)
        else:
            prompt = continuation_prompt(chunk, doc_kind, last_entry_desc, start, end, doc.total_chars)

        response = _call_model(client, model, prompt)
        calls_made += 1

        if i == 0:
            regime_str = _parse_header(response, "REGIME", "unknown")
            try:
                regime = CitationRegime(regime_str)
            except ValueError:
                regime = CitationRegime.UNKNOWN

        entries = _json_array_from_response(response)
        for entry in entries:
            all_citations.append(
                Citation(
                    source_doc_title=doc_title,
                    citation_number=str(entry.get("citation_number")) if entry.get("citation_number") is not None else None,
                    list_type=regime.value,
                    cited_authors=entry.get("authors"),
                    cited_year=entry.get("year"),
                    cited_title=entry.get("title"),
                    cited_venue=entry.get("venue"),
                    cited_url_doi=entry.get("url_or_doi"),
                    confidence="high",
                )
            )

        if entries:
            last = entries[-1]
            last_entry_desc = f"{last.get('citation_number', '')} {last.get('title', '')}".strip()

        continues = _parse_header(response, "CONTINUES", "false").lower() == "true"
        if not continues or i == len(chunks) - 1:
            break

    status = ExtractionStatus.ZERO_CITATIONS if not all_citations else ExtractionStatus.COMPLETE
    return ExtractionResult(
        log_entry=ExtractionLogEntry(
            doc_title=doc_title,
            source_type=source_type,
            publisher=publisher,
            url_used=doc.url_or_path,
            source_record_url=source_record_url,
            extraction_method=f"llm_fetch_direct, {calls_made} call(s), model={model}",
            citation_regime=regime,
            citations_extracted=len(all_citations),
            status=status,
        ),
        citations=all_citations,
    )
