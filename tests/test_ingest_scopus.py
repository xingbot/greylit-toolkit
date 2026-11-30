"""Tests for greylit.ingest.scopus.

The fixture below is a small, synthetic Scopus-shaped CSV (not real excerpts
from any tracked document) exercising the format's real quirks found while
validating this adapter against an actual Scopus export:

- a normal row with a well-formed "References" column (one entry with a DOI,
  one with the "x.x" no-DOI placeholder);
- a row whose "References" field is wrapped in single quotes instead of
  being properly CSV-double-quoted (the exact malformation that broke a
  naive `pandas.read_csv`/`csv.reader` call on the real file), including an
  escaped internal apostrophe and a literal double-quote inside it;
- reference entries covering each of the trailing-identifier shapes this
  adapter has to tell apart: a DOI with a stray internal space (a line-wrap
  artifact), a bare domain/URL with no "https://" prefix, a "doi.org/..."
  URL (normalized down to a bare DOI), an "#NAME?" Excel-formula-error
  placeholder, and a legal citation with no identifier at all (nothing to
  strip off);
- a row with an empty References column.
"""

from __future__ import annotations

from pathlib import Path

from greylit.ingest.scopus import load_scopus_export

HEADER = (
    "Authors,Author(s) ID,Title,Year,Source title,Volume,Issue,Art. No.,"
    "Page start,Page end,Page count,Cited by,DOI,Link Affiliations,"
    "Authors with Affiliation,Abstract,Author Keywords,Index Keywords,"
    "Molecular Sequence Numbers,Chemicals/CAS,Tradenames,Manufacturers,"
    "Funding Details,References,Correspondence Address,Editors,Sponsors,"
    "Publisher,Conference name,Conference date,Conference location,"
    "Conference code,ISSN,ISBN,CODEN,PubMed ID,Language of Original Document,"
    "Abbreviated Source Title,Document Type,Publication Stage,Access Type,"
    "Source,EID"
)
_N_COLS = len(HEADER.split(","))


def _row(title: str, references: str, *, doi: str = "NA", eid: str = "2-s2.0-1") -> str:
    """Build one well-quoted CSV data row for the fixture header above."""
    fields = ["Jane Doe"] * 1
    cells = [
        "Jane Doe", "1", title, "2024", "Test Journal", "NA", "NA", "NA",
        "NA", "NA", "NA", "NA", doi, "NA", "Jane Doe, Test U", "NA", "NA",
        "NA", "NA", "NA", "NA", "NA", "NA", references, "NA", "NA", "NA",
        "NA", "NA", "NA", "NA", "NA", "NA", "NA", "NA", "NA", "NA", "NA",
        "", "", "", "", eid,
    ]
    assert len(cells) == _N_COLS, (len(cells), _N_COLS)

    def _csv_cell(v: str) -> str:
        if any(c in v for c in (",", '"', "\n")):
            return '"' + v.replace('"', '""') + '"'
        return v

    del fields
    return ",".join(_csv_cell(c) for c in cells)


def _write_fixture(tmp_path: Path, extra_row: str) -> Path:
    normal_refs = (
        "smith john, a well cited paper, 10.1000/xyz123; "
        "doe jane, an uncited working paper, x.x"
    )
    lines = [
        HEADER,
        _row("A normal document", normal_refs, doi="10.2000/normal", eid="2-s2.0-100"),
        extra_row,
    ]
    p = tmp_path / "scopus.csv"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_normal_row_parses_doi_and_placeholder_entries(tmp_path):
    extra = _row("Another document", "unused, x.x", eid="2-s2.0-999")
    path = _write_fixture(tmp_path, extra)
    pubs, cits = load_scopus_export(path)

    assert len(pubs) == 2
    first = next(p for p in pubs if p.title == "A normal document")
    assert first.doi == "10.2000/normal"
    assert first.external_id == "2-s2.0-100"
    assert first.source_system == "scopus"

    its_cits = [c for c in cits if c.source_doc_title == "A normal document"]
    assert len(its_cits) == 2
    with_doi = next(c for c in its_cits if c.cited_url_doi)
    assert with_doi.cited_url_doi == "10.1000/xyz123"
    assert with_doi.cited_title == "smith john, a well cited paper"
    placeholder = next(c for c in its_cits if not c.cited_url_doi)
    assert placeholder.cited_title == "doe jane, an uncited working paper"


def test_single_quote_wrapped_references_field_is_repaired(tmp_path):
    # The malformation found in the real file: the References field is
    # wrapped in '...' instead of "...", with an escaped internal apostrophe
    # and a literal double-quote -- both of which must survive the repair.
    raw_refs = (
        "author a, it\\'s a \"tricky\" title, 10.3000/abc; "
        "author b, second ref, x.x"
    )
    # Built positionally (not via `_row`'s own CSV quoting, since this cell
    # deliberately uses the file's non-standard single-quote wrapping) so
    # the field count can't drift out of sync with `_N_COLS` by hand-count.
    cells = ["NA"] * _N_COLS
    cells[0] = "Jonas B. Sandbrink"
    cells[1] = "2"
    cells[2] = "Panoptic dual-use management"
    cells[3] = "2023"
    cells[4] = "University of Oxford"
    cells[14] = '"Jonas B. Sandbrink, University of Oxford"'
    cells[23] = f"'{raw_refs}'"
    cells[36:41] = ["", "", "", "", ""]
    cells[42] = "2-s2.0-77338911367"
    row = ",".join(cells)
    path = _write_fixture(tmp_path, row)
    pubs, cits = load_scopus_export(path)

    broken = next(p for p in pubs if p.title == "Panoptic dual-use management")
    assert broken.external_id == "2-s2.0-77338911367"

    its_cits = [c for c in cits if c.source_doc_title == "Panoptic dual-use management"]
    assert len(its_cits) == 2
    tricky = next(c for c in its_cits if c.cited_url_doi == "10.3000/abc")
    assert tricky.cited_title == 'author a, it\'s a "tricky" title'


def test_reference_tail_shapes(tmp_path):
    refs = (
        "a author, doi with space, 10.1234/ab cd.ef; "
        "b author, bare domain url, arxiv.org/abs/1234.5678; "
        "c author, doi dot org url, https://doi.org/10.5555/zzz; "
        "d author, excel formula error, #NAME?; "
        "cfr, a legal citation with no identifier at all"
    )
    row = _row("Tail shapes document", refs, eid="2-s2.0-200")
    path = _write_fixture(tmp_path, row)
    _, cits = load_scopus_export(path)
    its_cits = {c.cited_title: c.cited_url_doi for c in cits if c.source_doc_title == "Tail shapes document"}

    assert its_cits["a author, doi with space"] == "10.1234/abcd.ef"
    assert its_cits["b author, bare domain url"] == "arxiv.org/abs/1234.5678"
    assert its_cits["c author, doi dot org url"] == "10.5555/zzz"
    assert its_cits["d author, excel formula error"] is None
    # No recognizable identifier shape at all -> whole entry kept together,
    # nothing truncated off of it.
    assert "cfr, a legal citation with no identifier at all" in its_cits
    assert its_cits["cfr, a legal citation with no identifier at all"] is None


def test_empty_references_column_yields_no_citations(tmp_path):
    row = _row("No references document", "NA", eid="2-s2.0-300")
    path = _write_fixture(tmp_path, row)
    pubs, cits = load_scopus_export(path)
    assert any(p.title == "No references document" for p in pubs)
    assert not [c for c in cits if c.source_doc_title == "No references document"]


def test_unrepairable_row_raises_with_line_number(tmp_path):
    # Far too few fields, and not the single-quote-wrapped pattern this
    # adapter knows how to fix, so it must be reported, not silently
    # dropped or guessed at.
    bad_row = "Jane Doe,1,Incomplete row"
    path = _write_fixture(tmp_path, bad_row)
    try:
        load_scopus_export(path)
    except ValueError as exc:
        assert "line(s)" in str(exc)
    else:
        raise AssertionError("expected ValueError for an unrepairable row")
