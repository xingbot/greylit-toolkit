"""Write greylit-toolkit's internal models out to spreadsheet workbooks.

Two shapes are supported:
 - `write_extraction_workbook`: the two-sheet `extraction_log` /
   `grey_lit_citations` format that `greylit.extract` produces per-document
   results in, and that `greylit.ingest.greylit_log` reads back in.
 - `write_corpus_workbook`: a broader multi-sheet workbook (`publications`,
   `people`, `orgs`, `citations`) for a merged corpus after entity resolution
   and ingestion from multiple sources — the generalized equivalent of a
   hand-curated literature tracker.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill

from greylit.models import (
    Citation,
    ExtractionLogEntry,
    Organization,
    Person,
    Publication,
)

# Below this row count, also write a CSV alongside the Parquet file — small
# enough to open by hand, per the user's own confirmed preference
# ("Parquet, CSV for small data").
DEFAULT_CSV_THRESHOLD = 5000

_FONT = "Arial"
_HEADER_FILL = "4472C4"


def _style_sheet(ws, headers: list[str]) -> None:
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(name=_FONT, size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=_HEADER_FILL)
        cell.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"


def _append_row(ws, values: list) -> None:
    ws.append(values)
    for cell in ws[ws.max_row]:
        cell.font = Font(name=_FONT, size=10)
        cell.alignment = Alignment(vertical="top", wrap_text=True)


def write_extraction_workbook(
    path: str | Path,
    log_entries: list[ExtractionLogEntry],
    citations: list[Citation],
) -> None:
    wb = openpyxl.Workbook()
    log_ws = wb.active
    log_ws.title = "extraction_log"
    _style_sheet(
        log_ws,
        [
            "Doc_Title", "Source_Type", "Publisher", "URL_Used", "Notion_Record_URL",
            "Extraction_Method", "Citation_Regime", "Citations_Extracted", "Status", "Notes",
        ],
    )
    for e in log_entries:
        _append_row(
            log_ws,
            [
                e.doc_title, e.source_type, e.publisher, e.url_used, e.source_record_url,
                e.extraction_method, e.citation_regime.value, e.citations_extracted, e.status.value, e.notes,
            ],
        )

    cit_ws = wb.create_sheet("grey_lit_citations")
    _style_sheet(
        cit_ws,
        [
            "Source_Doc_Title", "Citation_Number", "List_Type", "Cited_Authors", "Cited_Year",
            "Cited_Title", "Cited_Venue", "Cited_URL_DOI", "Also_Cited_As", "Confidence", "Notes",
        ],
    )
    for c in citations:
        _append_row(
            cit_ws,
            [
                c.source_doc_title, c.citation_number, c.list_type, c.cited_authors, c.cited_year,
                c.cited_title, c.cited_venue, c.cited_url_doi, c.also_cited_as, c.confidence, c.notes,
            ],
        )

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def write_network_tables(
    out_dir: str | Path,
    vertices: pd.DataFrame,
    edges: pd.DataFrame,
    *,
    csv_threshold: int = DEFAULT_CSV_THRESHOLD,
) -> dict[str, Path]:
    """Write the `(vertices, edges)` tables from `greylit.network.build_corpus_tables`
    as Parquet, ready for `igraph::graph_from_data_frame()` in R:

        vertices_r <- arrow::read_parquet("documents.parquet")
        edges_r    <- arrow::read_parquet("citation_edges.parquet")
        g <- igraph::graph_from_data_frame(edges_r, directed = TRUE, vertices = vertices_r)

    Requires `pyarrow` (install the `parquet` extra: `pip install
    greylit-toolkit[parquet]`) — imported lazily so the base package doesn't
    need it. Below `csv_threshold` rows, a CSV copy is also written (small
    corpora are easier to spot-check by eye; large ones should stay in
    Parquet, which is both smaller on disk and much faster to load in R at
    the scale this toolkit targets).

    Returns a dict of the paths actually written, keyed
    "documents_parquet" / "documents_csv" / "citation_edges_parquet" / "citation_edges_csv".
    """
    try:
        import pyarrow  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            "write_network_tables requires pyarrow. Install it with: "
            "pip install greylit-toolkit[parquet]"
        ) from exc

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    for name, df in [("documents", vertices), ("citation_edges", edges)]:
        parquet_path = out_dir / f"{name}.parquet"
        df.to_parquet(parquet_path, index=False)
        written[f"{name}_parquet"] = parquet_path
        if len(df) <= csv_threshold:
            csv_path = out_dir / f"{name}.csv"
            df.to_csv(csv_path, index=False)
            written[f"{name}_csv"] = csv_path

    return written


def write_corpus_workbook(
    path: str | Path,
    *,
    publications: list[Publication] | None = None,
    people: list[Person] | None = None,
    orgs: list[Organization] | None = None,
    citations: list[Citation] | None = None,
) -> None:
    wb = openpyxl.Workbook()
    first = True

    def _sheet(name: str):
        nonlocal first
        if first:
            ws = wb.active
            ws.title = name
            first = False
            return ws
        return wb.create_sheet(name)

    if publications:
        ws = _sheet("publications")
        _style_sheet(
            ws,
            ["Title", "Date", "Year", "Authors", "Source_Title", "Category", "Peer_Reviewed",
             "DOI", "PMID", "Dimensions_ID", "URL", "Source_System", "Notes"],
        )
        for p in publications:
            _append_row(
                ws,
                [p.title, p.date, p.year, p.authors, p.source_title, p.category, p.peer_reviewed,
                 p.doi, p.pmid, p.dimensions_id, p.url, p.source_system, p.notes],
            )

    if people:
        ws = _sheet("people")
        _style_sheet(ws, ["Name", "Total", "Authorship", "Acknowledgements", "Editorship", "Affiliations", "Aliases"])
        for person in people:
            _append_row(
                ws,
                [person.name, person.total, person.authorship_count, person.acknowledgement_count,
                 person.editorship_count, "; ".join(person.affiliations), "; ".join(person.aliases)],
            )

    if orgs:
        ws = _sheet("orgs")
        _style_sheet(ws, ["Org", "Total", "Aliases"])
        for org in orgs:
            _append_row(ws, [org.name, org.total, "; ".join(org.aliases)])

    if citations:
        ws = _sheet("citations")
        _style_sheet(
            ws,
            ["Source_Doc_Title", "Citation_Number", "List_Type", "Cited_Authors", "Cited_Year",
             "Cited_Title", "Cited_Venue", "Cited_URL_DOI", "Confidence", "Notes"],
        )
        for c in citations:
            _append_row(
                ws,
                [c.source_doc_title, c.citation_number, c.list_type, c.cited_authors, c.cited_year,
                 c.cited_title, c.cited_venue, c.cited_url_doi, c.confidence, c.notes],
            )

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
