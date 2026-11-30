"""Adapter for Scopus literature-search exports (CSV).

Scopus's CSV export is the dataset shape ``bibliometrix::convert2df(dbsource =
"scopus")`` expects, and the one bibliometrix is best tuned for -- but
bibliometrix keeps each document's cited-reference list as one opaque string
rather than individual, queryable records, and it doesn't cross-resolve a
cited work against the corpus's own documents (see ``greylit.network.build``).
This adapter does both: it reads the per-document "References" column (a
semicolon-joined list of "<authors>, <title>, <DOI-or-URL-or-placeholder>"
entries) into one ``Citation`` record per cited work, so the result can go
straight into ``build_corpus_tables`` / ``write_network_tables`` like any
other source in this package.

Known data-quality wrinkle this adapter works around: a Scopus CSV that has
been hand-edited or re-exported through another tool can end up with a row
whose "References" field is wrapped in single quotes (``'...'``) instead of
being properly CSV-double-quoted. That breaks a naive ``csv.reader`` /
``pandas.read_csv`` call outright -- a ``ParserError`` citing a wildly wrong
field count on that one row -- because every comma embedded in that field is
then read as a column boundary. ``_repair_quoting`` detects and fixes exactly
that pattern per line before parsing; a line it can't fix is reported via
``ValueError``, never silently dropped.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from greylit.models import Citation, Publication

# A field delimited with single quotes instead of a proper CSV double-quote
# -- e.g. ...,'authors, "title in quotes", 10.1/x; more...',... -- matched
# lazily up to the first unescaped closing quote followed by the next
# delimiter (an escaped apostrophe inside the field is written `\'`).
_SINGLE_QUOTE_FIELD = re.compile(r",'((?:\\.|[^'\\])*)'(?=,)")

_DOI_RE = re.compile(r"^10\.\S+/\S+$", re.IGNORECASE)
_URL_HINT_RE = re.compile(r"(https?://|www\.|\.(?:com|org|gov|edu)\b)", re.IGNORECASE)
_DOI_ORG_RE = re.compile(r"doi\.org/(10\..+)$", re.IGNORECASE)
# "x.x" is this export format's own placeholder for "no DOI found"; "#NAME?"
# is an Excel formula-error value, evidently left over from whatever
# spreadsheet formula originally tried to pull a DOI out of each reference.
# Both mean the same thing: no identifier, not "the identifier is literally
# the text '#NAME?'".
_NO_ID_SENTINELS = {"x.x", "#name?"}


def _repair_quoting(line: str) -> str:
    """Rewrite a single-quote-wrapped field as a proper double-quoted CSV
    field: unescape `\\'` back to `'`, and escape any literal `"` as `""`."""

    def _sub(match: re.Match) -> str:
        content = match.group(1).replace("\\'", "'").replace('"', '""')
        return ',"' + content + '"'

    return _SINGLE_QUOTE_FIELD.sub(_sub, line, count=1)


def _parse_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        raw_lines = f.readlines()
    if not raw_lines:
        return [], []

    header = next(csv.reader(io.StringIO(raw_lines[0])))
    n_cols = len(header)

    rows: list[list[str]] = []
    unrepaired: list[int] = []
    for i, line in enumerate(raw_lines[1:], start=2):
        if not line.strip():
            continue
        row = next(csv.reader(io.StringIO(line)))
        if len(row) != n_cols:
            row = next(csv.reader(io.StringIO(_repair_quoting(line))))
        if len(row) != n_cols:
            unrepaired.append(i)
            continue
        rows.append(row)

    if unrepaired:
        raise ValueError(
            f"{path}: could not parse line(s) {unrepaired} into {n_cols} fields "
            "even after attempting the single-quote-field repair -- check these "
            "rows by hand for unescaped quoting."
        )
    return header, rows


def _get(row: list[str], header: list[str], col: str) -> str | None:
    if col not in header:
        return None
    value = row[header.index(col)].strip()
    return value if value and value.upper() != "NA" else None


def _normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().lower()
    return value or None


def _split_references(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(";") if part.strip()]


def _parse_reference_entry(entry: str) -> tuple[str, str | None]:
    """Split one reference entry into `(cited_title_blob, cited_url_doi)`.

    Only the trailing comma-segment is ever treated as an identifier, and
    only when it's recognizably a DOI, a URL/domain, or one of this export's
    "no identifier" placeholders. Anything else is left as a single blob:
    this would rather under-split a reference than mis-split an author list
    away from its title, since there's no reliable boundary between the two
    in Scopus's own reference strings.
    """
    last_comma = entry.rfind(",")
    if last_comma == -1:
        return entry, None

    title_blob = entry[:last_comma].strip()
    tail = entry[last_comma + 1 :].strip()
    tail_nospace = re.sub(r"\s+", "", tail)

    if tail_nospace.lower() in _NO_ID_SENTINELS:
        return title_blob, None

    if _DOI_RE.match(tail_nospace):
        return title_blob, _normalize_doi(tail_nospace)

    if _URL_HINT_RE.search(tail):
        doi_org_match = _DOI_ORG_RE.search(tail_nospace)
        if doi_org_match:
            return title_blob, _normalize_doi(doi_org_match.group(1))
        return title_blob, tail.lower()

    # Tail isn't a recognized identifier shape -- keep the whole entry
    # together rather than truncating off what's probably real title text
    # (e.g. a legal/regulatory citation with no DOI at all: "cfr, 15
    # c.f.r. ... 734.8(a)").
    return entry, None


def load_scopus_export(path: str | Path) -> tuple[list[Publication], list[Citation]]:
    """Load a Scopus CSV export into (`Publication` records, `Citation`
    edges). Citations come from the per-document "References" column: one
    `Citation` per cited work, cross-resolvable like any other source via
    `greylit.network.build_corpus_tables` once a DOI is recovered.

    Each `Citation.cited_title` is the raw, un-split "<authors>, <title>"
    text for that reference -- this adapter does not attempt to separate
    authors from title within it (there's no reliable boundary in Scopus's
    own reference strings), so `cited_authors` is left `None`.
    """
    p = Path(path)
    header, rows = _parse_rows(p)

    publications: list[Publication] = []
    citations: list[Citation] = []

    for row in rows:
        title = _get(row, header, "Title")
        if not title:
            continue

        year_raw = _get(row, header, "Year")
        year = int(year_raw) if year_raw and year_raw.isdigit() else None

        publications.append(
            Publication(
                title=title,
                authors=_get(row, header, "Authors"),
                source_title=_get(row, header, "Source title"),
                year=year,
                doi=_normalize_doi(_get(row, header, "DOI")),
                pmid=_get(row, header, "PubMed ID"),
                external_id=_get(row, header, "EID"),
                category="peer-reviewed",
                peer_reviewed=True,
                source_system="scopus",
            )
        )

        refs_raw = _get(row, header, "References")
        if not refs_raw:
            continue
        for entry in _split_references(refs_raw):
            cited_title, cited_doi = _parse_reference_entry(entry)
            citations.append(
                Citation(
                    source_doc_title=title,
                    list_type="scopus_reference_list",
                    cited_title=cited_title,
                    cited_url_doi=cited_doi,
                    confidence="high",
                    notes="Scopus reference string; authors/title not split (no reliable boundary).",
                )
            )

    return publications, citations
