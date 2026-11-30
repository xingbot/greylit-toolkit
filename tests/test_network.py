from greylit.models import Citation
from greylit.network import build_citation_graph, build_cocitation_graph, most_cited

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
