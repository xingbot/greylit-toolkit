"""Build a unified, scale-ready vertex/edge table pair from a merged corpus.

This is the piece `bibliometrix` doesn't do well for a purpose-built corpus:
when a document your corpus already treats as a primary source (a
`Publication`) is *also* cited by another document in the corpus, this
collapses both into the same graph node instead of creating a duplicate
"external" node for the cited-work side. That only works because
`greylit.network.citations.cited_key` and `.publication_key` use the same
identifier precedence (DOI > PMID > Dimensions ID > external_id > title).

The output is two plain `pandas.DataFrame`s — a vertex table and an edge
table — deliberately *not* a networkx graph, so this step has no networkx
dependency and scales by staying columnar: `greylit.export.write_network_tables`
serializes them to Parquet (or CSV for small corpora), and
`igraph::graph_from_data_frame()` on the R side builds the graph directly
from those two tables without needing Python at all. For hundreds of
thousands of rows this resolution step is a handful of dict lookups per
citation (O(n)), not the quadratic/python-loop patterns that make
`bibliometrix` slow on large, non-Dimensions corpora.

Resolution here is **exact-key only** (DOI/PMID/Dimensions-ID/external-ID,
or exact normalized title). It deliberately does not fuzzy-match titles the
way `greylit.entities` does for author names — fuzzy title matching across
tens of thousands of documents is a real future improvement (see
CONTRIBUTING.md), not something this function should silently approximate.
"""

from __future__ import annotations

import pandas as pd

from greylit.models import Citation, Publication

from .citations import cited_key, publication_key


def _normalize_title(title: str | None) -> str | None:
    if not title:
        return None
    return " ".join(title.split()).strip().lower()


def build_corpus_tables(
    publications: list[Publication],
    citations: list[Citation],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return `(vertices, edges)` DataFrames for the whole corpus.

    `vertices` has one row per distinct work (every `Publication`, plus a
    stub row for every cited work that didn't resolve to one), columns:
    `key`, `title`, `year`, `authors`, `source_title`, `doi`, `url`,
    `kind` ("corpus" | "external").

    `edges` has one row per `Citation`, columns: `source_key`, `target_key`,
    `confidence`, `list_type`, `citation_number`, `also_cited_as`.
    """
    vertices: dict[str, dict] = {}
    title_index: dict[str, str] = {}  # normalized title -> key, for corpus pubs only

    for p in publications:
        key = publication_key(p)
        vertices[key] = {
            "key": key,
            "title": p.title,
            "year": p.year,
            "authors": p.authors,
            "source_title": p.source_title,
            "doi": p.doi,
            "url": p.url,
            "kind": "corpus",
        }
        norm = _normalize_title(p.title)
        if norm and norm not in title_index:
            title_index[norm] = key

    edge_rows = []
    for c in citations:
        # Prefer an already-known corpus key for the source document (exact
        # title match), falling back to the raw title as its own key so a
        # source document not otherwise in `publications` still gets a node.
        norm_source = _normalize_title(c.source_doc_title)
        source_key = title_index.get(norm_source, c.source_doc_title)

        raw_cited_key = cited_key(c)
        norm_cited = _normalize_title(c.cited_title)
        resolved_key = title_index.get(norm_cited, raw_cited_key) if norm_cited else raw_cited_key

        if resolved_key not in vertices:
            vertices[resolved_key] = {
                "key": resolved_key,
                "title": c.cited_title or resolved_key,
                "year": _safe_int(c.cited_year),
                "authors": c.cited_authors,
                "source_title": c.cited_venue,
                "doi": c.cited_url_doi,
                "url": c.cited_url_doi,
                "kind": "external",
            }
        if source_key not in vertices:
            vertices[source_key] = {
                "key": source_key,
                "title": c.source_doc_title,
                "year": None,
                "authors": None,
                "source_title": None,
                "doi": None,
                "url": None,
                "kind": "external",
            }

        edge_rows.append(
            {
                "source_key": source_key,
                "target_key": resolved_key,
                "confidence": c.confidence,
                "list_type": c.list_type,
                "citation_number": c.citation_number,
                "also_cited_as": c.also_cited_as,
            }
        )

    vertices_df = pd.DataFrame(vertices.values())
    edges_df = pd.DataFrame(
        edge_rows,
        columns=["source_key", "target_key", "confidence", "list_type", "citation_number", "also_cited_as"],
    )
    return vertices_df, edges_df


def _safe_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip()[:4])
    except (ValueError, TypeError):
        return None
