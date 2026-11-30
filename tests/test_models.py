from greylit.models import (
    Citation,
    CitationRegime,
    ExtractionLogEntry,
    ExtractionStatus,
    Publication,
)


def test_extraction_log_entry_defaults():
    entry = ExtractionLogEntry(doc_title="Example Report")
    assert entry.citation_regime == CitationRegime.UNKNOWN
    assert entry.status == ExtractionStatus.PENDING
    assert entry.citations_extracted == 0


def test_citation_minimal():
    c = Citation(source_doc_title="Example Report", cited_title="Some Cited Work")
    assert c.confidence == "high"
    assert c.cited_authors is None


def test_publication_roundtrip_dict():
    pub = Publication(title="A Paper", year=2024, source_system="pubmed")
    data = pub.model_dump()
    assert data["title"] == "A Paper"
    restored = Publication(**data)
    assert restored == pub
