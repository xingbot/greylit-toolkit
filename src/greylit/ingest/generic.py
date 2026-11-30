"""Generic CSV/XLSX ingestion for sources with no dedicated adapter.

Pass a `mapping` from `Publication` field names to your file's column names;
anything you don't map is left as `None`. This is the escape hatch for
institutional repositories or any other source with no dedicated adapter —
write a mapping once and reuse it, rather than needing a bespoke adapter
module for every possible data source.

For a Scopus CSV export specifically, prefer `greylit.ingest.load_scopus_export`
instead: it also parses each document's own "References" column into
individual `Citation` records, which this generic loader (metadata only,
no citations) can't do. `SCOPUS_EXAMPLE_MAPPING` below is still here for the
metadata-only case (e.g. you don't need the cited-reference list).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from greylit.models import Publication

#: Example mapping for a typical Scopus CSV export; adjust column names to
#: match whatever your export actually contains, since Scopus's own export
#: options can change which columns are present.
SCOPUS_EXAMPLE_MAPPING = {
    "title": "Title",
    "authors": "Authors",
    "year": "Year",
    "source_title": "Source title",
    "doi": "DOI",
}


def _get_mapped(row: pd.Series, mapping: dict[str, str], field: str) -> str | None:
    col = mapping.get(field)
    if col and col in row.index and pd.notna(row[col]):
        return str(row[col])
    return None


def load_generic(
    path: str | Path,
    mapping: dict[str, str],
    *,
    sheet_name: str | int = 0,
    source_system: str = "generic",
    category: str | None = None,
) -> list[Publication]:
    p = Path(path)
    df = pd.read_csv(p) if p.suffix.lower() == ".csv" else pd.read_excel(p, sheet_name=sheet_name)

    publications = []
    for _, row in df.iterrows():
        title_col = mapping.get("title")
        if not title_col or title_col not in row.index or pd.isna(row[title_col]):
            continue
        year = None
        if "year" in mapping and mapping["year"] in row.index and pd.notna(row[mapping["year"]]):
            try:
                year = int(row[mapping["year"]])
            except (ValueError, TypeError):
                year = None

        publications.append(
            Publication(
                title=str(row[title_col]),
                authors=_get_mapped(row, mapping, "authors"),
                source_title=_get_mapped(row, mapping, "source_title"),
                year=year,
                doi=_get_mapped(row, mapping, "doi"),
                url=_get_mapped(row, mapping, "url"),
                category=category,
                source_system=source_system,
            )
        )
    return publications
