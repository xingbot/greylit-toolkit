"""Dimensions API publication records -> ``greylit.corpus`` documents.

Reads the JSONL written by ``greylit.dimensions.run_pulls`` and maps each
record onto ``Document``, keeping what the API adds over the web export:

- per-author ``researcher_id`` (namespace ``dimensions``) and ORCID in
  ``author_ids``, for ``greylit.identity``;
- structured affiliation names; funder names; ``supporting_grant_ids``;
  ``acknowledgements`` + ``funding_section`` text;
- ``type`` mapped to ``doc_type`` (preprint servers detected as usual).

**Dates.** Dimensions normalises incomplete dates to ``YYYY-MM-DD`` ("2018-01"
becomes "2018-01-01", per its docs). Taken at face value that fakes
precision, and the corpus merge prefers the more precise date, so a padded
day ``01`` is read as month precision and ``-01-01`` as year precision.
``date_online`` is preferred when present: it is closer to first
availability, which is what event-window analyses need.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from greylit.corpus.adapters import SourceRecord
from greylit.corpus.model import DocType, Document
from greylit.corpus.normalize import classify_doc_type, normalize_doi, parse_year

_TYPE_MAP = {"article": DocType.JOURNAL, "preprint": DocType.PREPRINT, "proceeding": DocType.CONFERENCE,
             "chapter": DocType.BOOK, "monograph": DocType.BOOK, "book": DocType.BOOK, "seminar": DocType.OTHER}


def depad_date(d: str | None) -> str | None:
    """'2018-01-01' -> '2018'; '2018-05-01' -> '2018-05'; else unchanged."""
    if not d or len(d) < 10:
        return d or None
    d = d[:10]
    if d.endswith("-01-01"):
        return d[:4]
    if d.endswith("-01"):
        return d[:7]
    return d


def _name(a: dict) -> str:
    first, last = (a.get("first_name") or "").strip(), (a.get("last_name") or "").strip()
    return f"{first} {last}".strip() or (a.get("raw_name") or "").strip()


def _orcids(v) -> list[str]:
    """All ORCIDs on an author record. The API returns a list (sometimes
    with several ORCIDs: one person, two registrations, merged by
    Dimensions) or, in older payloads, a stringified list ("['0000-...']")."""
    if not v:
        return []
    if isinstance(v, list):
        items = v
    else:
        items = re.findall(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", str(v))
    return sorted({str(x).strip() for x in items if str(x).strip()})


def record_to_document(r: dict) -> Document:
    authors, author_ids, affs = [], [], []
    for a in r.get("authors") or []:
        authors.append(_name(a))
        ids = {}
        if a.get("researcher_id"):
            ids["dimensions"] = a["researcher_id"]
        orcids = _orcids(a.get("orcid"))
        if orcids:
            # several ORCIDs for one author are kept together ("A|B"):
            # greylit.identity links on each and treats them as one person.
            ids["orcid"] = "|".join(orcids)
        author_ids.append(ids)
        for aff in a.get("affiliations") or []:
            nm = aff.get("name") or aff.get("raw_affiliation")
            if nm and nm not in affs:
                affs.append(nm)
    doi = normalize_doi(r.get("doi"))
    venue = (r.get("journal") or {}).get("title") if isinstance(r.get("journal"), dict) else None
    venue = venue or r.get("proceedings_title") or r.get("book_title") or r.get("publisher")
    dtype = _TYPE_MAP.get(r.get("type"), DocType.UNKNOWN)
    if dtype in (DocType.JOURNAL, DocType.UNKNOWN):
        dtype = classify_doc_type(r.get("type"), doi=doi, venue=venue, default=dtype)
    date = depad_date(r.get("date_online")) or depad_date(r.get("date"))
    funders = [f.get("name") for f in (r.get("funders") or []) if isinstance(f, dict) and f.get("name")]
    ack = " ".join(x for x in [r.get("acknowledgements"), r.get("funding_section")] if x) or None
    return Document(
        title=r.get("title") or "",
        year=r.get("year") or parse_year(date),
        date=date,
        doc_type=dtype,
        raw_type="; ".join(x for x in [r.get("type"), r.get("document_type")] if x) or None,
        venue=venue,
        doi=doi,
        pmid=r.get("pmid"),
        dimensions_id=r.get("id"),
        authors=authors,
        author_ids=author_ids if any(author_ids) else [],
        affiliations=affs,
        funders=funders,
        grant_ids=list(r.get("supporting_grant_ids") or []),
        references=[f"dimensions:{x}" for x in (r.get("reference_ids") or [])],
        abstract=r.get("abstract"),
        acknowledgments=ack,
    )


def from_dimensions_api(path: str | Path, **_) -> list[SourceRecord]:
    """Corpus adapter for a pull's JSONL output (``adapter: dimensions_api``)."""
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                if r.get("title"):
                    out.append(SourceRecord(record_to_document(r), r.get("id")))
    return out
