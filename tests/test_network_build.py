from greylit.models import Citation, Publication
from greylit.network import build_corpus_tables


def test_cross_resolution_collapses_internal_citation_to_one_vertex():
    """A corpus document that is also cited by another corpus document
    should produce exactly one vertex, not a duplicate 'external' stub —
    this is the cross-resolution bibliometrix doesn't do for non-Dimensions
    corpora."""
    publications = [
        Publication(title="Doc A", doi="10.1/a"),
        Publication(title="Doc B", doi="10.1/b"),
    ]
    citations = [
        # Doc B cites Doc A by DOI -> should resolve to Doc A's own vertex.
        Citation(source_doc_title="Doc B", cited_title="Doc A", cited_url_doi="10.1/a"),
        # Doc A cites something outside the corpus.
        Citation(source_doc_title="Doc A", cited_title="External Work", cited_url_doi="10.1/ext"),
    ]

    vertices, edges = build_corpus_tables(publications, citations)

    assert len(vertices) == 3  # Doc A, Doc B, External Work — no duplicate for Doc A
    doc_a_rows = vertices[vertices["key"] == "10.1/a"]
    assert len(doc_a_rows) == 1
    assert doc_a_rows.iloc[0]["kind"] == "corpus"

    external_rows = vertices[vertices["key"] == "10.1/ext"]
    assert external_rows.iloc[0]["kind"] == "external"

    assert set(edges["source_key"]) == {"10.1/b", "10.1/a"}
    assert set(edges["target_key"]) == {"10.1/a", "10.1/ext"}


def test_title_only_resolution_without_doi():
    """When neither side has a DOI, an exact (normalized) title match still
    resolves a citation to the corpus's own vertex for that document."""
    publications = [Publication(title="  A Report   on   Things  ")]
    citations = [
        Citation(source_doc_title="Other Doc", cited_title="a report on things"),
    ]

    vertices, edges = build_corpus_tables(publications, citations)

    corpus_rows = vertices[vertices["kind"] == "corpus"]
    assert len(corpus_rows) == 1
    resolved_key = corpus_rows.iloc[0]["key"]
    assert edges.iloc[0]["target_key"] == resolved_key


def test_source_document_not_in_publications_still_gets_a_vertex():
    citations = [Citation(source_doc_title="Untracked Source", cited_title="Some Work")]
    vertices, _edges = build_corpus_tables([], citations)

    assert "Untracked Source" in set(vertices["key"])
    assert vertices.loc[vertices["key"] == "Untracked Source", "kind"].iloc[0] == "external"


def test_empty_inputs_produce_empty_frames_with_expected_columns():
    vertices, edges = build_corpus_tables([], [])
    assert len(vertices) == 0
    assert list(edges.columns) == [
        "source_key", "target_key", "confidence", "list_type", "citation_number", "also_cited_as",
    ]
