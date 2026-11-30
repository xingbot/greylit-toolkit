from pathlib import Path

from greylit.ingest import load_dimensions_export, load_pubmed_export

FIXTURES = Path(__file__).parent / "fixtures"


def test_load_pubmed_export():
    pubs = load_pubmed_export(FIXTURES / "sample_pubmed.csv")
    assert len(pubs) == 3
    titles = {p.title for p in pubs}
    assert "Toy Study of Example Phenomena" in titles
    first = next(p for p in pubs if p.pmid == "10000001")
    assert first.year == 2023
    assert first.doi == "10.1000/example.1"
    assert first.source_system == "pubmed"
    assert first.peer_reviewed is True


def test_load_dimensions_export():
    pubs, citations = load_dimensions_export(FIXTURES / "sample_dimensions.csv")
    assert len(pubs) == 2
    pub1 = next(p for p in pubs if p.dimensions_id == "pub-001")
    assert pub1.title == "Toy Dimensions Paper One"
    assert pub1.year == 2023

    # "Cited references" column should produce resolved Citation edges
    cited_titles = {c.cited_title for c in citations if c.source_doc_title == "Toy Dimensions Paper One"}
    assert cited_titles == {"Example Cited Work A", "Example Cited Work B"}
    assert all(c.list_type == "dimensions_resolved" for c in citations)
