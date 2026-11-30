"""Generalized data model for a mixed indexed/grey-literature research corpus.

This schema is deliberately source-agnostic: `greylit.ingest` adapters map
PubMed exports, Dimensions/Scopus exports, and grey-literature extractions
(produced by `greylit.extract`) all into these same shapes, so downstream
entity resolution and citation-network code (`greylit.entities`,
`greylit.network`) doesn't need to know where a record came from.

It mirrors the shape of a typical hand-curated literature-tracking workbook
(a `publications` sheet, a `people`/`orgs` roll-up, a `citations` edge table)
without carrying any project-specific coding fields — those belong in your
own downstream analysis, not in this shared schema.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class CitationRegime(str, Enum):
    """The six citation-structure patterns observed across grey literature.

    Knowing which regime a document uses up front tells you which extraction
    strategy to use and sets expectations for how complete the result can be
    (see docs/METHOD.md).
    """

    NONE = "none"  # no citations at all (blog posts, event pages, announcements)
    INLINE_LINKS_ONLY = "inline_links_only"  # hyperlinks in body text, no formal list
    NUMBERED_ENDNOTES = "numbered_endnotes"  # endnotes only, no separate reference list
    HYBRID_LIST_AND_ENDNOTES = "hybrid_list_and_endnotes"  # both, overlapping
    FORMAL_REFERENCE_LIST = "formal_reference_list"  # author-date APA/Chicago-style list
    SCANNED_NO_TEXT_LAYER = "scanned_no_text_layer"  # image-only PDF; needs OCR
    UNKNOWN = "unknown"


class ExtractionStatus(str, Enum):
    COMPLETE = "complete"
    COMPLETE_LOW_CONFIDENCE = "complete_low_confidence"
    ZERO_CITATIONS = "zero_citations"
    ZERO_CITATIONS_CAVEAT = "zero_citations_caveat"
    BLOCKED = "blocked"
    DEFERRED_LARGE = "deferred_large"
    PENDING = "pending"


class ExtractionLogEntry(BaseModel):
    """One row per source document processed by `greylit.extract`."""

    doc_title: str
    source_type: str | None = None  # e.g. "Think Tank-NGO", "Government-IGO Policy"
    publisher: str | None = None
    url_used: str | None = None
    source_record_url: str | None = None  # e.g. a tracker/database record this came from
    extraction_method: str | None = None  # e.g. "llm_fetch_direct, paginated (2 calls)"
    citation_regime: CitationRegime = CitationRegime.UNKNOWN
    citations_extracted: int = 0
    status: ExtractionStatus = ExtractionStatus.PENDING
    notes: str | None = None


class Citation(BaseModel):
    """One citation/reference entry extracted from a source document.

    This is an *edge* in a citation graph (source_doc -> cited work), not a
    publication record in its own right — a cited work may later be resolved
    against a `Publication` if it also appears as a primary source in the
    corpus, but that resolution is a separate step (see `greylit.network`).
    """

    source_doc_title: str
    citation_number: str | None = None  # as printed in the source (may be non-numeric)
    list_type: str | None = None  # "reference_list" | "endnote" | "inline_link" | etc.
    cited_authors: str | None = None
    cited_year: str | None = None
    cited_title: str | None = None
    cited_venue: str | None = None
    cited_url_doi: str | None = None
    also_cited_as: str | None = None  # cross-reference if duplicated elsewhere in the doc
    confidence: str = "high"  # "high" | "medium" | "low" — see docs/METHOD.md
    notes: str | None = None


class Publication(BaseModel):
    """A primary source in the corpus (peer-reviewed article, preprint, or
    grey-literature report)."""

    title: str
    date: str | None = None
    year: int | None = None
    authors: str | None = None  # raw author string as printed; resolve via `greylit.entities`
    acknowledgements: str | None = None
    editors: str | None = None
    funders: str | None = None
    source_title: str | None = None  # journal / outlet / publisher
    category: str | None = None  # e.g. peer-reviewed, preprint, think-tank, government
    peer_reviewed: bool | None = None
    doi: str | None = None
    pmid: str | None = None
    dimensions_id: str | None = None
    external_id: str | None = None  # a stable ID from the caller's own dataset (e.g. a tracker row ID)
    url: str | None = None
    notes: str | None = None
    source_system: str | None = None  # "pubmed" | "dimensions" | "greylit_extract" | ...


class Person(BaseModel):
    """A resolved person entity, aggregated across one or more publications."""

    name: str
    total: int = 0
    authorship_count: int = 0
    acknowledgement_count: int = 0
    editorship_count: int = 0
    affiliations: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)  # raw-string variants merged into this entity


class Organization(BaseModel):
    """A resolved organization entity (affiliation, funder, or event host)."""

    name: str
    total: int = 0
    aliases: list[str] = Field(default_factory=list)


class Grant(BaseModel):
    name: str
    organization: str | None = None
    focus_area: str | None = None
    amount: str | None = None
    date: str | None = None
    source: str | None = None


class Event(BaseModel):
    name: str
    date: str | None = None
    host: str | None = None
    funders: str | None = None
    attendees: str | None = None
