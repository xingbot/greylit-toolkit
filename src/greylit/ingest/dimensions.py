"""Adapter for Dimensions.ai literature-search exports.

Dimensions exports vary in which columns are included depending on what the
user ticked at export time, but two shapes are common in practice: a "full"
export (Title, Authors, Research Organizations, Funder, Times cited, ...) and
a narrower "citation network" export that additionally includes a
semicolon-or-pipe-delimited "Cited references" column — that column is the
one piece of this package's citation-graph work that *doesn't* need grey-lit
extraction, because Dimensions already resolved it for indexed literature.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from greylit.models import Citation, Publication


def _split_multi(value) -> list[str]:
    if pd.isna(value):
        return []
    text = str(value)
    for sep in ("; ", ";", " | ", "|"):
        if sep in text:
            return [v.strip() for v in text.split(sep) if v.strip()]
    return [text.strip()] if text.strip() else []


def load_dimensions_export(
    path: str | Path, sheet_name: str | int = 0
) -> tuple[list[Publication], list[Citation]]:
    """Load a Dimensions export into (`Publication` records, `Citation`
    edges). The `Citation` list is only populated for rows whose "Cited
    references" column is present and non-empty; most Dimensions exports
    don't include that column unless specifically requested."""
    p = Path(path)
    if p.suffix.lower() == ".csv":
        df = pd.read_csv(p)
    else:
        df = pd.read_excel(p, sheet_name=sheet_name)

    publications: list[Publication] = []
    citations: list[Citation] = []

    for _, row in df.iterrows():
        title = row.get("Title")
        if pd.isna(title):
            continue
        year_raw = row.get("PubYear")
        year = int(year_raw) if pd.notna(year_raw) else None

        publications.append(
            Publication(
                title=str(title),
                authors=str(row.get("Authors")) if pd.notna(row.get("Authors")) else None,
                source_title=(
                    str(row.get("Source title"))
                    if pd.notna(row.get("Source title"))
                    else str(row.get("Source title/Anthology title"))
                    if pd.notna(row.get("Source title/Anthology title"))
                    else None
                ),
                year=year,
                doi=str(row.get("DOI")) if pd.notna(row.get("DOI")) else None,
                pmid=str(row.get("PMID")) if "PMID" in row.index and pd.notna(row.get("PMID")) else None,
                dimensions_id=str(row.get("Publication ID")) if pd.notna(row.get("Publication ID")) else None,
                url=str(row.get("Dimensions URL")) if pd.notna(row.get("Dimensions URL")) else None,
                category="peer-reviewed",
                peer_reviewed=True,
                source_system="dimensions",
            )
        )

        cited_refs_col = next((c for c in df.columns if c.strip().lower() == "cited references"), None)
        if cited_refs_col:
            for ref in _split_multi(row.get(cited_refs_col)):
                citations.append(
                    Citation(
                        source_doc_title=str(title),
                        list_type="dimensions_resolved",
                        cited_title=ref,
                        confidence="high",
                        notes="Resolved by Dimensions, not by greylit.extract.",
                    )
                )

    return publications, citations
