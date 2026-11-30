from greylit.models import Citation, Publication
from greylit.network import (
    build_citation_graph,
    build_cocitation_graph,
    cited_key,
    most_cited,
    publication_key,
)

CITATIONS = [
    Citation(source_doc_title="Doc A", cited_title="Work X", cited_url_doi="doi:x"),
    Citation(source_doc_title="Doc A", cited_title="Work Y", cited_url_doi="doi:y"),
    Citation(source_doc_title="Doc B", cited_title="Work X", cited_url_doi="doi:x"),
    Citation(source_doc_title="Doc B", cited_title="Work Z", cited_url_doi="doi:z"),
    Citation(source_doc_title="Doc C", cited_title="Work X", cited_url_doi="doi:x"),
]


def test_build_citation_graph_edges():
    g = build_citation_graph(CITATIONS)
    assert g.has_edge("Doc A", "doi:x")
    assert g.has_edge("Doc B", "doi:z")
    assert g.nodes["doi:x"]["kind"] == "cited"
    assert g.nodes["Doc A"]["kind"] == "source"


def test_build_cocitation_graph_weights():
    g = build_cocitation_graph(CITATIONS)
    # Work X and Work Y are co-cited once (by Doc A)
    assert g.has_edge("doi:x", "doi:y")
    assert g["doi:x"]["doi:y"]["weight"] == 1
    # Work X and Work Z are co-cited once (by Doc B)
    assert g.has_edge("doi:x", "doi:z")
    # Work Y and Work Z are never co-cited
    assert not g.has_edge("doi:y", "doi:z")


def test_most_cited_ranks_by_distinct_source_count():
    ranked = most_cited(CITATIONS, top_n=3)
    top_title, top_count = ranked[0]
    assert top_title == "Work X"
    assert top_count == 3


def test_cited_key_and_publication_key_share_precedence():
    """Same precedence on both sides is what lets build_corpus_tables
    collapse a cited work onto its own Publication vertex."""
    c = Citation(source_doc_title="Doc", cited_title="T", cited_url_doi="10.1/x")
    p = Publication(title="T", doi="10.1/x")
    assert cited_key(c) == publication_key(p) == "10.1/x"

    # Falls through to title when no DOI/PMID/Dimensions-ID/external_id.
    c2 = Citation(source_doc_title="Doc", cited_title="Only A Title")
    p2 = Publication(title="Only A Title")
    assert cited_key(c2) == publication_key(p2) == "Only A Title"


def test_doi_keys_are_case_folded():
    """Different sources case DOIs differently (publisher casing vs.
    lowercased grey-lit/Scopus pipelines); without folding, the same work
    would silently fail to collapse to one vertex in build_corpus_tables."""
    c = Citation(source_doc_title="Doc", cited_title="T", cited_url_doi="10.1/ABC")
    p = Publication(title="T", doi="10.1/abc")
    assert cited_key(c) == publication_key(p) == "10.1/abc"
