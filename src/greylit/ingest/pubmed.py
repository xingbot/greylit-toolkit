"""Adapter for PubMed citation-manager exports (the CSV/XLSX you get from
PubMed's "Save" > "Citation manager" or "CSV" export).

Expected columns (PubMed's own export headers — present/absent columns are
handled gracefully, since exactly which columns PubMed includes has varied
over time): PMID, Title, Authors, Citation, First Author, Journal/Book,
Publication Year, Create Date, PMCID, NIHMS ID, DOI.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from greylit.models import Publication

_COLUMN_CANDIDATES = {
    "pmid": ["PMID"],
    "title": ["Title"],
    "authors": ["Authors"],
    "journal": ["Journal/Book", "Journal"],
    "year": ["Publication Year", "PubYear"],
    "doi": ["DOI"],
    "pmcid": ["PMCID"],
}


def _first_present(row: pd.Series, candidates: list[str]) -> str | None:
    for c in candidates:
        if c in row.index and pd.notna(row[c]):
            return str(row[c])
    return None


def load_pubmed_export(path: str | Path, sheet_name: str | int = 0) -> list[Publication]:
    """Load a PubMed export (CSV or a single sheet of an XLSX) into
    `Publication` records."""
    p = Path(path)
    if p.suffix.lower() == ".csv":
        df = pd.read_csv(p)
    else:
        df = pd.read_excel(p, sheet_name=sheet_name)

    publications = []
    for _, row in df.iterrows():
        title = _first_present(row, _COLUMN_CANDIDATES["title"])
        if not title:
            continue
        year_raw = _first_present(row, _COLUMN_CANDIDATES["year"])
        year = int(year_raw) if year_raw and year_raw.isdigit() else None
        publications.append(
            Publication(
                title=title,
                authors=_first_present(row, _COLUMN_CANDIDATES["authors"]),
                source_title=_first_present(row, _COLUMN_CANDIDATES["journal"]),
                year=year,
                doi=_first_present(row, _COLUMN_CANDIDATES["doi"]),
                pmid=_first_present(row, _COLUMN_CANDIDATES["pmid"]),
                category="peer-reviewed",
                peer_reviewed=True,
                source_system="pubmed",
            )
        )
    return publications
