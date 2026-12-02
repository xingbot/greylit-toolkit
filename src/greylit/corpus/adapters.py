"""Source adapters: one raw export in, a list of ``SourceRecord``s out.

Every adapter reads the export as text (so IDs like ``0012`` or years like
``2023`` don't become floats), normalizes identifiers, dates, name lists and
document type with ``greylit.corpus.normalize``, and keeps the record's own
ID in its source for the provenance table. None of them merges anything;
that is ``greylit.corpus.merge``'s job.

Adapters are registered by name in ``ADAPTERS`` so a corpus config file can
refer to them (see ``greylit.corpus.config``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .model import DocType, Document
from .normalize import (
    classify_doc_type,
    clean_str,
    normalize_doi,
    normalize_url,
    parse_bool,
    parse_date,
    parse_year,
    split_list,
    split_names,
)


@dataclass
class SourceRecord:
    """A document as one source describes it, before merging."""

    document: Document
    record_id: str | None  # the record's own ID in its source (EID, PMID, tracker row ID, ...)


def read_table(path: str | Path, sheet: str | int = 0, skip_preamble: str | None = None) -> pd.DataFrame:
    """Read a CSV/TSV/XLSX export with every column as text. If
    ``skip_preamble`` is given, lines before the first line containing that
    header text are skipped (Dimensions exports start with an "About the
    data" line)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in {".xlsx", ".xlsm", ".xls"}:
        df = pd.read_excel(p, sheet_name=sheet, dtype=str)
    else:
        skip = 0
        if skip_preamble:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                for i, line in enumerate(f):
                    if skip_preamble in line:
                        skip = i
                        break
                    if i > 20:
                        break
        df = pd.read_csv(p, dtype=str, keep_default_na=False, skiprows=skip,
                         sep="\t" if suffix == ".tsv" else ",", encoding="utf-8-sig")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def _col(row: pd.Series, *candidates: str):
    """First non-missing value among candidate column names."""
    for c in candidates:
        if c in row.index:
            v = clean_str(row[c])
            if v is not None:
                return v
    return None


def _doi_and_url(*values) -> tuple[str | None, str | None]:
    """A "DOI" column often holds a URL instead (trackers, grey literature).
    Return (doi, url) from whichever values carry them."""
    doi = url = None
    for v in values:
        if v is None:
            continue
        doi = doi or normalize_doi(v)
        url = url or normalize_url(v)
    return doi, url


# -- Scopus -----------------------------------------------------------------------


_SCOPUS_AUTHOR_ID = re.compile(r"^\d{6,}$")


def from_scopus(path: str | Path, external_id_columns: dict[str, str] | None = None, **_) -> list[SourceRecord]:
    """Scopus CSV export (the format ``bibliometrix::convert2df(dbsource =
    "scopus")`` reads). Uses the Scopus ingest adapter's quoting repair for
    hand-edited files. Authors come from "Author full names" when present
    (one "Surname, Given (id)" per entry), else "Authors"; affiliations from
    "Affiliations"; funders from "Funding Details".

    Per-author Scopus IDs are taken from "Author full names" or from
    "Author(s) ID", but only when there is one plausible ID (6+ digits) per
    author: hand-assembled Scopus-format files sometimes reuse "Author(s)
    ID" for something else. ``external_id_columns`` maps a namespace to a
    column holding a *document* ID, e.g. ``{"tracker": "Author(s) ID"}``
    for such a file, so it joins the tracker exactly."""
    from greylit.ingest.scopus import _parse_rows

    header, rows = _parse_rows(Path(path))
    df = pd.DataFrame(rows, columns=[h.strip() for h in header], dtype=str)
    out = []
    for _, row in df.iterrows():
        title = _col(row, "Title")
        if not title:
            continue
        full = _col(row, "Author full names")
        if full:
            entries = split_list(full, ";")
            authors = [a.split(" (")[0].strip() for a in entries]
            ids = [m.group(1) if (m := re.search(r"\((\d{6,})\)\s*$", a)) else None for a in entries]
        else:
            authors = split_list(_col(row, "Authors"), ";")
            ids = [x.strip() for x in (_col(row, "Author(s) ID") or "").split(";") if x.strip()]
            if len(ids) != len(authors) or not all(_SCOPUS_AUTHOR_ID.match(x) for x in ids):
                ids = []
        author_ids = [{"scopus": i} if i else {} for i in ids] if any(ids) else []
        doi, url = _doi_and_url(_col(row, "DOI"), _col(row, "Link"))
        raw_type = _col(row, "Document Type")
        stage = _col(row, "Publication Stage")
        venue = _col(row, "Source title")
        doc = Document(
            title=title,
            year=parse_year(_col(row, "Year")),
            date=parse_date(_col(row, "Year")),
            doc_type=classify_doc_type(raw_type, doi=doi, venue=venue),
            raw_type="; ".join(x for x in [raw_type, stage] if x) or None,
            venue=venue,
            doi=doi,
            url=url,
            pmid=_col(row, "PubMed ID"),
            scopus_eid=_col(row, "EID"),
            authors=authors,
            author_ids=author_ids,
            affiliations=split_list(_col(row, "Affiliations"), ";"),
            funders=split_list(_col(row, "Funding Details"), ";"),
            abstract=_col(row, "Abstract"),
            acknowledgments=_col(row, "Funding Texts", "Funding Text 1"),
        )
        for ns, column in (external_id_columns or {}).items():
            v = _col(row, column)
            if v:
                doc.external_ids[ns] = v
        out.append(SourceRecord(doc, doc.scopus_eid))
    return out


# -- Dimensions ---------------------------------------------------------------------


def from_dimensions(path: str | Path, sheet: str | int = 0, **_) -> list[SourceRecord]:
    """Dimensions publication export (CSV or XLSX from the web app). Handles
    the "About the data" preamble line and both the older ("Source title")
    and newer ("Source title/Anthology title") venue headers."""
    df = read_table(path, sheet=sheet, skip_preamble="Publication ID")
    out = []
    for _, row in df.iterrows():
        title = _col(row, "Title")
        if not title:
            continue
        doi, url = _doi_and_url(_col(row, "DOI"))
        venue = _col(row, "Source title/Anthology title", "Source title", "Source Title")
        raw_type = _col(row, "Publication Type", "Document Type", "Type")
        date = parse_date(_col(row, "Publication Date", "PubDate")) or parse_date(_col(row, "PubYear"))
        doc = Document(
            title=title,
            year=parse_year(_col(row, "PubYear", "Publication Year")) or parse_year(date),
            date=date,
            doc_type=classify_doc_type(raw_type, doi=doi, venue=venue),
            raw_type=raw_type,
            venue=venue,
            doi=doi,
            url=url or normalize_url(_col(row, "Dimensions URL")),
            pmid=_col(row, "PubMed ID", "PMID"),
            dimensions_id=_col(row, "Publication ID"),
            authors=split_list(_col(row, "Authors"), ";"),
            author_ids=_aligned_ids(_col(row, "Authors"), _col(row, "Dimensions researcher IDs",
                                                               "Researcher IDs", "Researcher ID"), "dimensions"),
            affiliations=split_list(_col(
                row, "Authors Affiliations - Name of Research organization",
                "Research Organizations - standardized", "Authors Affiliations"), ";"),
            funders=split_list(_col(row, "Funder", "Funders"), ";"),
            grant_ids=split_list(_col(row, "Grant IDs of Supporting Grants", "Grant IDs"), ";"),
            abstract=_col(row, "Abstract"),
            acknowledgments=" ".join(x for x in [_col(row, "Acknowledgements"), _col(row, "Funding")] if x) or None,
        )
        out.append(SourceRecord(doc, doc.dimensions_id))
    return out


def _aligned_ids(names, ids, namespace: str) -> list[dict[str, str]]:
    """Per-author IDs from a parallel ";"-separated column, only if it lines
    up one-to-one with the author list ("" entries allowed)."""
    if not names or not ids:
        return []
    n = [x for x in str(names).split(";") if x.strip()]
    i = [x.strip() for x in str(ids).split(";")]
    if len(i) != len(n):
        return []
    return [{namespace: x} if x else {} for x in i]


# -- PubMed -------------------------------------------------------------------------


def from_pubmed(path: str | Path, sheet: str | int = 0, **_) -> list[SourceRecord]:
    """PubMed CSV export ("Save" > "CSV"). Everything in PubMed is treated
    as a journal record unless its DOI or venue marks it as a preprint."""
    df = read_table(path, sheet=sheet)
    out = []
    for _, row in df.iterrows():
        title = _col(row, "Title")
        if not title:
            continue
        doi, _ = _doi_and_url(_col(row, "DOI"))
        venue = _col(row, "Journal/Book", "Journal")
        doc = Document(
            title=title,
            year=parse_year(_col(row, "Publication Year", "PubYear")),
            date=parse_date(_col(row, "Publication Year", "PubYear")),
            doc_type=classify_doc_type(None, doi=doi, venue=venue, default=DocType.JOURNAL),
            venue=venue,
            doi=doi,
            pmid=_col(row, "PMID"),
            authors=split_names(_col(row, "Authors")),
        )
        pmcid = _col(row, "PMCID")
        if pmcid:
            doc.external_ids["pmcid"] = pmcid
        out.append(SourceRecord(doc, doc.pmid))
    return out


# -- grey-literature extraction log ----------------------------------------------


def from_extraction_log(path: str | Path, sheet: str | int = 0, id_namespace: str = "tracker", **_) -> list[SourceRecord]:
    """The extraction log written by ``greylit extract`` / the
    extract-citations skill (either the toolkit's ``Doc_Title``/``URL_Used``
    workbook headers or a project CSV with ``doc_title``/``url_used``). If
    the log carries the tracker's row ID (an ``ID`` column), it is kept under
    ``external_ids[id_namespace]`` so log rows join to tracker rows exactly."""
    if Path(path).suffix.lower() in {".xlsx", ".xlsm"} and sheet == 0:
        sheet = "extraction_log"
    df = read_table(path, sheet=sheet)
    out = []
    for _, row in df.iterrows():
        title = _col(row, "doc_title", "Doc_Title", "title", "Title")
        if not title:
            continue
        doi, url = _doi_and_url(_col(row, "url_used", "URL_Used", "url", "URL"),
                                _col(row, "source_record_url", "Source_Record_URL"))
        raw_type = _col(row, "source_type", "Source_Type")
        doc = Document(
            title=title,
            doc_type=classify_doc_type(raw_type, doi=doi, default=DocType.GREY_LIT),
            raw_type=raw_type,
            venue=_col(row, "publisher", "Publisher"),
            doi=doi,
            url=url,
        )
        rec_id = _col(row, "ID", "id", "source_ID")
        if rec_id:
            doc.external_ids[id_namespace] = rec_id
        out.append(SourceRecord(doc, rec_id))
    return out


# -- tracker / any table with a column mapping --------------------------------------

# Defaults fit a Notion literature-tracker export; override any of them in
# the corpus config. Values may be a list of candidate column names.
TRACKER_DEFAULT_COLUMNS: dict[str, str | list[str]] = {
    "id": ["ID", "Id", "id"],
    "title": ["Title", "Name"],
    "year": ["Year", "Publication Year"],
    "date": ["Date", "Publication Date", "Published"],
    "doi": ["DOI", "doi"],
    "url": ["URL", "Url", "Link"],
    "authors": ["Authors", "Author(s)"],
    "affiliations": ["Affiliations", "Organizations"],
    "funders": ["Funders", "Funders/Support", "Funder", "Funding"],
    "venue": ["Source Title", "Source title", "Venue", "Publisher", "Outlet"],
    "type": ["Type", "Masthead Section", "Document Type", "Category"],
    "peer_reviewed": ["Peer reviewed", "Peer Reviewed", "Peer-reviewed"],
    "abstract": ["Abstract"],
}


def from_table(
    path: str | Path,
    *,
    columns: dict[str, str | list[str]] | None = None,
    flags: dict[str, str | dict] | None = None,
    author_sep: str | None = None,
    list_sep: str = ";",
    id_namespace: str = "tracker",
    default_type: str = "unknown",
    sheet: str | int = 0,
    **_,
) -> list[SourceRecord]:
    """Any table with a column mapping: a Notion tracker export, a
    hand-maintained sheet, an institutional-repository dump.

    ``columns`` maps canonical fields (keys of ``TRACKER_DEFAULT_COLUMNS``)
    to the table's column name(s); unmapped fields fall back to the
    defaults. ``flags`` maps flag names to either a yes/no column, e.g.
    ``{"bsai_focus": "BSAI Focus"}`` (true for "Yes", "true", "1", a
    checkmark; anything else that isn't blank or "No" is an error rather
    than a guess), or a multi-select column and the option to look for,
    e.g. ``{"bsai_focus": {"column": "Tags", "value": "BSAI Focus"}}``.
    ``author_sep`` is ``None`` for the "Surname Initials, ..." / "First
    Last, ..." rule (see ``normalize.split_names``), or a literal separator
    such as ``";"`` for inverted "Last, First; ..." lists.
    """
    cols = {**TRACKER_DEFAULT_COLUMNS, **(columns or {})}

    def get(row, field):
        c = cols.get(field)
        if c is None:
            return None
        return _col(row, *([c] if isinstance(c, str) else c))

    df = read_table(path, sheet=sheet)
    out = []
    for _, row in df.iterrows():
        title = get(row, "title")
        if not title:
            continue
        doi, url = _doi_and_url(get(row, "doi"), get(row, "url"))
        raw_type = get(row, "type")
        venue = get(row, "venue")
        date = parse_date(get(row, "date")) or parse_date(get(row, "year"))
        doc = Document(
            title=title,
            year=parse_year(get(row, "year")) or parse_year(date),
            date=date,
            doc_type=classify_doc_type(raw_type, doi=doi, venue=venue,
                                       peer_reviewed=get(row, "peer_reviewed"),
                                       default=DocType(default_type)),
            raw_type=raw_type,
            venue=venue,
            doi=doi,
            url=url,
            authors=split_names(get(row, "authors"), sep=author_sep),
            affiliations=split_list(get(row, "affiliations"), list_sep),
            funders=split_list(get(row, "funders"), list_sep),
            abstract=get(row, "abstract"),
        )
        for name, column in (flags or {}).items():
            doc.flags[name] = _flag_value(row, column, name)
        rec_id = get(row, "id")
        if rec_id:
            doc.external_ids[id_namespace] = rec_id
        out.append(SourceRecord(doc, rec_id))
    return out


def _flag_value(row: pd.Series, spec, name: str) -> bool:
    """A flag spec is either a column name (a yes/no/checkbox column) or
    ``{"column": ..., "value": ...}`` for a multi-select column, true when
    that value is one of the cell's comma- or semicolon-separated options."""
    if isinstance(spec, dict):
        column, value = spec["column"], spec.get("value")
    else:
        column, value = spec, None
    if column not in row.index:
        raise KeyError(f"Flag column {column!r} (for flag {name!r}) not found in table.")
    raw = clean_str(row[column])
    if raw is None:
        return False
    if value is not None:
        options = {t.strip().lower() for t in raw.replace(";", ",").split(",")}
        return str(value).strip().lower() in options
    b = parse_bool(raw)
    if b is None:
        raise ValueError(
            f"Flag {name!r}: column {column!r} holds {raw!r}, which is not yes/no. "
            "For a multi-select column, give the flag as {column: ..., value: ...}."
        )
    return b


def _dimensions_api(path, **kw):
    # Lazy import: greylit.dimensions imports from greylit.corpus.
    from greylit.dimensions.records import from_dimensions_api

    return from_dimensions_api(path, **kw)


ADAPTERS = {
    "scopus": from_scopus,
    "dimensions": from_dimensions,
    "dimensions_api": _dimensions_api,
    "pubmed": from_pubmed,
    "extraction_log": from_extraction_log,
    "tracker": from_table,
    "table": from_table,
}
