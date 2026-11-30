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
from openpyxl.styles import Alignment, Font, PatternFill

from greylit.models import (
    Citation,
    ExtractionLogEntry,
    Organization,
    Person,
    Publication,
)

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
