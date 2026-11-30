"""Round-trip adapter for greylit-toolkit's own extraction output.

`greylit.extract` produces an `ExtractionLogEntry` + list of `Citation` per
document; `greylit.cli` writes these out to a two-sheet workbook
(`extraction_log`, `grey_lit_citations`). This module reads that workbook
back in, so it can be merged with `greylit.ingest.pubmed` /
`greylit.ingest.dimensions` output into one corpus for
`greylit.entities` / `greylit.network`.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from greylit.models import (
    Citation,
    CitationRegime,
    ExtractionLogEntry,
    ExtractionStatus,
)


def load_extraction_workbook(path: str | Path) -> tuple[list[ExtractionLogEntry], list[Citation]]:
    p = Path(path)
    log_df = pd.read_excel(p, sheet_name="extraction_log")
    cit_df = pd.read_excel(p, sheet_name="grey_lit_citations")

    log_entries = []
    for _, row in log_df.iterrows():
        try:
            regime = CitationRegime(str(row.get("Citation_Regime")))
        except ValueError:
            regime = CitationRegime.UNKNOWN
        try:
            status = ExtractionStatus(str(row.get("Status")))
        except ValueError:
            status = ExtractionStatus.PENDING
        log_entries.append(
            ExtractionLogEntry(
                doc_title=str(row.get("Doc_Title")),
                source_type=_none_if_nan(row.get("Source_Type")),
                publisher=_none_if_nan(row.get("Publisher")),
                url_used=_none_if_nan(row.get("URL_Used")),
                source_record_url=_none_if_nan(row.get("Notion_Record_URL")),
                extraction_method=_none_if_nan(row.get("Extraction_Method")),
                citation_regime=regime,
                citations_extracted=int(row.get("Citations_Extracted") or 0),
                status=status,
                notes=_none_if_nan(row.get("Notes")),
            )
        )

    citations = []
    for _, row in cit_df.iterrows():
        citations.append(
            Citation(
                source_doc_title=str(row.get("Source_Doc_Title")),
                citation_number=_none_if_nan(row.get("Citation_Number")),
                list_type=_none_if_nan(row.get("List_Type")),
                cited_authors=_none_if_nan(row.get("Cited_Authors")),
                cited_year=_none_if_nan(row.get("Cited_Year")),
                cited_title=_none_if_nan(row.get("Cited_Title")),
                cited_venue=_none_if_nan(row.get("Cited_Venue")),
                cited_url_doi=_none_if_nan(row.get("Cited_URL_DOI")),
                also_cited_as=_none_if_nan(row.get("Also_Cited_As")),
                confidence=_none_if_nan(row.get("Confidence")) or "high",
                notes=_none_if_nan(row.get("Notes")),
            )
        )

    return log_entries, citations


def _none_if_nan(value):
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    s = str(value)
    return s if s and s.lower() != "nan" else None
