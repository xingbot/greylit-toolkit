"""Citation and cocitation network construction from `Citation` edge lists.

Works identically whether the `Citation` rows came from `greylit.extract`
(grey literature), `greylit.ingest.dimensions` (Dimensions' own resolved
citations), or any other adapter — the network code only cares about the
`source_doc_title` / `cited_title` edge, not where it came from.
"""

from __future__ import annotations

from collections import Counter, defaultdict

import networkx as nx

from greylit.models import Citation, Publication


def _normalize_identifier(value: str | None) -> str | None:
    """Fold a DOI/URL identifier to a consistent case for key comparison.

    DOIs are explicitly case-insensitive (per the DOI Foundation handbook),
    but different sources disagree on how they're cased on the page --
    PubMed/Dimensions exports tend to preserve the publisher's own casing,
    while some grey-lit and Scopus pipelines lowercase everything. Without
    this, two records of the same work would silently fail to collapse to
    one graph vertex in `greylit.network.build.build_corpus_tables` purely
    because of a casing difference, which defeats the entire point of using
    a stable key. Folding case is a one-way, lossy comparison key only --
    the original value is untouched everywhere it's displayed (e.g. the
    `doi`/`url` vertex attributes `build_corpus_tables` writes out).
    """
    if not value:
        return None
    value = value.strip().lower()
    return value or None


def cited_key(c: Citation) -> str:
    """A best-effort stable identifier for a cited work: prefer a DOI/URL
    (less ambiguous than title spelling variants), fall back to title."""
    doi = _normalize_identifier(c.cited_url_doi)
    return doi or c.cited_title or f"<uncited:{c.source_doc_title}:{c.citation_number}>"


# Backwards-compatible alias; prefer the public name in new code.
_cited_key = cited_key


def publication_key(p: Publication) -> str:
    """A best-effort stable identifier for a source-document Publication,
    using the same precedence as `cited_key` so a Publication and a Citation
    pointing at the same work resolve to the same graph node (see
    `greylit.network.build`). Precedence: DOI > PMID > Dimensions ID >
    caller-supplied external_id > title."""
    doi = _normalize_identifier(p.doi)
    return doi or p.pmid or p.dimensions_id or p.external_id or p.title


def build_citation_graph(citations: list[Citation]) -> nx.DiGraph:
    """A directed graph: source document --cites--> cited work.

    Node attributes: `kind` ("source" | "cited"), `title`. Edge attributes:
    `confidence`, `list_type`.
    """
    g = nx.DiGraph()
    for c in citations:
        cited_id = _cited_key(c)
        if not g.has_node(c.source_doc_title):
            g.add_node(c.source_doc_title, kind="source", title=c.source_doc_title)
        if not g.has_node(cited_id):
            g.add_node(cited_id, kind="cited", title=c.cited_title or cited_id)
        g.add_edge(
            c.source_doc_title,
            cited_id,
            confidence=c.confidence,
            list_type=c.list_type,
        )
    return g


def build_cocitation_graph(citations: list[Citation]) -> nx.Graph:
    """An undirected graph among *cited* works: an edge connects two works
    that are cited together by the same source document, weighted by how
    many source documents cite both."""
    by_source: dict[str, set[str]] = defaultdict(set)
    titles: dict[str, str] = {}
    for c in citations:
        cited_id = _cited_key(c)
        by_source[c.source_doc_title].add(cited_id)
        titles[cited_id] = c.cited_title or cited_id

    pair_counts: Counter[tuple[str, str]] = Counter()
    for cited_set in by_source.values():
        items = sorted(cited_set)
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                pair_counts[(items[i], items[j])] += 1

    g = nx.Graph()
    for cited_id, title in titles.items():
        g.add_node(cited_id, title=title)
    for (a, b), weight in pair_counts.items():
        g.add_edge(a, b, weight=weight)
    return g


def most_cited(citations: list[Citation], top_n: int = 25) -> list[tuple[str, int]]:
    """The works cited by the most distinct source documents, as
    (title_or_id, count) tuples, descending."""
    by_cited: dict[str, set[str]] = defaultdict(set)
    titles: dict[str, str] = {}
    for c in citations:
        cited_id = _cited_key(c)
        by_cited[cited_id].add(c.source_doc_title)
        titles[cited_id] = c.cited_title or cited_id
    counts = [(titles[cited_id], len(sources)) for cited_id, sources in by_cited.items()]
    return sorted(counts, key=lambda t: -t[1])[:top_n]


def export_graphml(g: nx.Graph, path: str) -> None:
    """Export for inspection in Gephi/Cytoscape. networkx's GraphML writer
    requires scalar attribute values, so anything list-like is stringified
    first."""
    g2 = g.copy()
    for _, data in g2.nodes(data=True):
        for k, v in list(data.items()):
            if isinstance(v, (list, set, tuple)):
                data[k] = "; ".join(str(x) for x in v)
    nx.write_graphml(g2, path)
