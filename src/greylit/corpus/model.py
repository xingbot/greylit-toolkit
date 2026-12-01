"""The canonical document record.

One row per distinct document in the corpus, whatever source(s) it came
from. This replaces parallel hand-maintained sheets (one per source or per
search batch) with a single table plus a provenance table recording which
source contained which document. Keeping sources apart is how
reconciliation gaps go unnoticed: a document present in one sheet and
missing from another is invisible unless something compares them.

Design notes:

- ``doc_id`` is assigned once and then kept: when a later source adds a DOI
  to a document first seen without one, the document keeps its ID (see
  ``greylit.corpus.merge``). Downstream tables (citations, author panels,
  event linkages) can key on it safely.
- ``authors``, ``affiliations`` and ``funders`` are lists of the strings a
  source printed. Turning author strings into durable identities (ORCID,
  OpenAlex, Dimensions researcher IDs) is a separate step on top of this
  table, not something an ingest adapter should guess at.
- ``flags`` holds corpus-specific boolean labels (e.g. ``bsai_mention``,
  ``bsai_focus``) by name. The schema stays generic: a different study
  defines different flags in its config, without changing code.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class DocType(str, Enum):
    JOURNAL = "journal"  # peer-reviewed journal article (incl. reviews, letters)
    PREPRINT = "preprint"  # arXiv, bioRxiv, medRxiv, SSRN, Research Square, ...
    GREY_LIT = "grey_lit"  # reports, white papers, policy documents, op-eds, news
    CONFERENCE = "conference"  # proceedings papers
    BOOK = "book"  # books and book chapters
    OTHER = "other"
    UNKNOWN = "unknown"


class Document(BaseModel):
    """One document, as merged from every source that contained it."""

    doc_id: str | None = None  # assigned by the corpus builder, then stable
    title: str
    year: int | None = None
    date: str | None = None  # ISO 8601, as precise as known: "2023", "2023-05", "2023-05-17"
    doc_type: DocType = DocType.UNKNOWN
    raw_type: str | None = None  # the source's own type label(s), for auditing doc_type
    venue: str | None = None  # journal, preprint server, or publisher

    doi: str | None = None  # normalized: lowercase, no resolver prefix
    pmid: str | None = None
    dimensions_id: str | None = None
    scopus_eid: str | None = None
    openalex_id: str | None = None
    url: str | None = None
    # Any other stable IDs, by namespace, e.g. {"tracker": "132"}.
    external_ids: dict[str, str] = Field(default_factory=dict)

    authors: list[str] = Field(default_factory=list)
    # Per-author identifiers from the same source as ``authors``, aligned by
    # position: author_ids[i] holds author i's IDs by namespace, e.g.
    # {"scopus": "57201234567", "orcid": "0000-0002-..."}. Empty when the
    # source gave none; resolution to persons is ``greylit.identity``'s job.
    author_ids: list[dict[str, str]] = Field(default_factory=list)
    affiliations: list[str] = Field(default_factory=list)
    funders: list[str] = Field(default_factory=list)
    grant_ids: list[str] = Field(default_factory=list)  # funder grant numbers, as exported (Dimensions)
    # Works this document cites, as namespaced IDs ("dimensions:pub.123",
    # "doi:10.1/x"), when a source provides a resolved reference list.
    references: list[str] = Field(default_factory=list)
    abstract: str | None = None
    # Funding statement / acknowledgments section text, when a source has it:
    # the raw material for framing analysis and for funder links the
    # structured fields miss.
    acknowledgments: str | None = None

    flags: dict[str, bool] = Field(default_factory=dict)

    # Provenance: every source system and batch this document appeared in.
    sources: list[str] = Field(default_factory=list)  # e.g. ["scopus", "tracker"]
    source_batch: list[str] = Field(default_factory=list)  # e.g. ["scopus_2025-03", "notion_2026-11"]


class ProvenanceRecord(BaseModel):
    """One (document, source record) pair: which source record was merged
    into which document, and how it was matched. A document seen in three
    sources has three rows."""

    doc_id: str
    source: str
    source_batch: str
    source_record_id: str | None = None  # the record's own ID in that source, if any
    match_method: str  # "new", or the key that matched: "doi", "pmid", ..., "title_year", "fuzzy_title"
    match_score: float | None = None  # similarity for fuzzy matches
    title: str | None = None  # the title as that source gave it, for auditing matches
