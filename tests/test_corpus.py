"""Tests for greylit.corpus: normalization, adapters, merge, IO, config."""

from pathlib import Path

import pytest

from greylit.corpus import (
    CorpusBuilder,
    DocType,
    build_from_config,
    from_dimensions,
    from_extraction_log,
    from_pubmed,
    from_scopus,
    from_table,
    read_corpus,
    version_links,
    write_corpus,
)
from greylit.corpus.normalize import (
    classify_doc_type,
    normalize_doi,
    normalize_title,
    normalize_url,
    parse_date,
    parse_year,
    split_names,
)

FX = Path(__file__).parent / "fixtures" / "corpus"
TRACKER_FLAGS = {"bsai_focus": "BSAI Focus", "bsai_mention": {"column": "Tags", "value": "BSAI Mention"}}


# -- normalization -------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("10.1000/ABC.1", "10.1000/abc.1"),
    ("https://doi.org/10.1000/abc.1", "10.1000/abc.1"),
    ("doi:10.1000/abc.1.", "10.1000/abc.1"),
    ("https://journals.example.com/doi/10.1000/abc.1/full", "10.1000/abc.1"),
    ("https://arxiv.org/abs/2301.00001v3", "10.48550/arxiv.2301.00001"),
    ("https://example.org/report", None),
    ("x.x", None),
    (None, None),
])
def test_normalize_doi(raw, expected):
    assert normalize_doi(raw) == expected


def test_normalize_url_strips_noise():
    assert normalize_url("http://WWW.Example.org/a/b/?utm_source=x&id=3#frag") == "https://example.org/a/b?id=3"
    assert normalize_url("not a url") is None


def test_normalize_title_folds_case_punctuation_and_site_suffix():
    a = normalize_title("There’s a ‘ChatGPT’ for biology. What could go wrong?")
    b = normalize_title("THERE S A CHATGPT FOR BIOLOGY: WHAT COULD GO WRONG")
    assert a == b
    assert normalize_title("How AI Can Help Prevent Disasters | Institute for Progress") == \
        normalize_title("How AI Can Help Prevent Disasters")
    # too short to be a title once stripped: keep the whole thing
    assert normalize_title("AI | Biosecurity") == "ai biosecurity"


def test_parse_year_and_date():
    assert parse_year("2023.0") == 2023 and parse_year(2023.0) == 2023
    assert parse_year("Published May 2021") == 2021 and parse_year("n/a") is None
    assert parse_date("2024-3-5") == "2024-03-05"
    assert parse_date("2024-03") == "2024-03"
    assert parse_date(2019) == "2019"


def test_split_names():
    assert split_names("Ada Alpha, Bo Beta and Cy Gamma et al.") == ["Ada Alpha", "Bo Beta", "Cy Gamma"]
    assert split_names("Alpha, Ada; Beta, Bo", sep=";") == ["Alpha, Ada", "Beta, Bo"]


@pytest.mark.parametrize("kwargs,expected", [
    ({"raw_type": "Article", "doi": "10.1101/2020.01.01.000001"}, DocType.PREPRINT),
    ({"raw_type": "Article", "venue": "medRxiv"}, DocType.PREPRINT),
    ({"raw_type": "Article", "peer_reviewed": "No"}, DocType.GREY_LIT),
    ({"raw_type": "Article", "peer_reviewed": "Yes"}, DocType.JOURNAL),
    ({"raw_type": "White Paper"}, DocType.GREY_LIT),
    ({"raw_type": "Op Ed"}, DocType.GREY_LIT),
    ({"raw_type": "Conference Paper"}, DocType.CONFERENCE),
    ({"raw_type": "Book Chapter"}, DocType.BOOK),
    ({"raw_type": "Review"}, DocType.JOURNAL),
    ({"peer_reviewed": "yes"}, DocType.JOURNAL),
    ({}, DocType.UNKNOWN),
])
def test_classify_doc_type(kwargs, expected):
    assert classify_doc_type(**kwargs) == expected


# -- adapters -----------------------------------------------------------------------

def test_tracker_adapter_flags_types_ids():
    recs = {r.record_id: r.document for r in from_table(FX / "tracker.csv", flags=TRACKER_FLAGS)}
    assert set(recs) == {"1", "2", "3", "4"}
    r1 = recs["1"]
    assert r1.url == "https://example.org/reports/toy-risks" and r1.doi is None
    assert r1.year == 2023 and r1.doc_type == DocType.GREY_LIT
    assert r1.authors == ["Ada Alpha", "Bo Beta"]
    assert r1.flags == {"bsai_focus": True, "bsai_mention": True}
    assert r1.external_ids == {"tracker": "1"}
    assert recs["2"].doi == "10.1000/toy.2" and recs["2"].doc_type == DocType.JOURNAL
    assert recs["3"].doc_type == DocType.GREY_LIT  # "Article" but not peer reviewed
    assert recs["3"].flags == {"bsai_focus": True, "bsai_mention": False}
    assert recs["4"].doi == "10.48550/arxiv.2301.00001" and recs["4"].doc_type == DocType.PREPRINT


def test_tracker_adapter_rejects_non_boolean_flag_column():
    with pytest.raises(ValueError, match="not yes/no"):
        from_table(FX / "tracker.csv", flags={"x": "Tags"})
    with pytest.raises(KeyError, match="not found"):
        from_table(FX / "tracker.csv", flags={"x": "No Such Column"})


def test_scopus_adapter():
    recs = {r.record_id: r.document for r in from_scopus(FX / "scopus.csv")}
    d = recs["2-s2.0-0002"]
    assert d.authors == ["Gamma, Cy", "Delta, Di"]  # from "Author full names", IDs stripped
    assert d.affiliations == ["Toy University", "Example Lab"]
    assert d.funders == ["Toy Foundation", "Example Agency"]
    assert d.pmid == "30000002" and d.doc_type == DocType.JOURNAL
    assert recs["2-s2.0-0099"].doc_type == DocType.CONFERENCE


def test_dimensions_adapter_skips_preamble():
    recs = from_dimensions(FX / "dimensions.csv")
    assert len(recs) == 7
    d = recs[0].document
    assert d.dimensions_id == "pub.002" and d.date == "2024-03-05"
    assert d.authors == ["Cy Gamma", "Di Delta"] and d.funders == ["Toy Foundation"]


def test_pubmed_and_extraction_log_adapters():
    pm = from_pubmed(FX / "pubmed.csv")
    assert pm[0].document.authors == ["Gamma C", "Delta D"]
    assert pm[0].document.external_ids == {"pmcid": "PMC0002"}
    log = from_extraction_log(FX / "extraction_log.csv")
    assert log[0].document.external_ids == {"tracker": "1"}
    assert log[0].document.doc_type == DocType.GREY_LIT


# -- merge --------------------------------------------------------------------------

def build(fuzzy=95.0):
    b = CorpusBuilder(fuzzy_threshold=fuzzy)
    reports = [
        b.add(from_table(FX / "tracker.csv", flags=TRACKER_FLAGS), "tracker", "tracker_t1"),
        b.add(from_scopus(FX / "scopus.csv"), "scopus", "scopus_t1"),
        b.add(from_dimensions(FX / "dimensions.csv"), "dimensions", "dims_t1"),
        b.add(from_pubmed(FX / "pubmed.csv"), "pubmed", "pubmed_t1"),
        b.add(from_extraction_log(FX / "extraction_log.csv"), "extraction_log", "log_t1"),
    ]
    return b, reports


def by_tracker(corpus, tid):
    return next(d for d in corpus.documents if d.external_ids.get("tracker") == tid)


def test_merge_matches_across_sources():
    b, reports = build()
    c = b.result()
    tracker, scopus, dims, pubmed, log = reports
    assert tracker.n_new == 4
    assert scopus.by_method == {"doi": 1, "url": 1, "new": 2}
    # dims: toy.2 by DOI; truncated-DOI article by title; preprint by DOI; its
    # journal version new; same-title-different-DOI new; the duplicated preprint
    # row by DOI (checked before the Dimensions ID); 2019 doc new
    assert dims.by_method == {"doi": 3, "title_year": 1, "new": 3}
    assert pubmed.by_method == {"doi": 1, "fuzzy_title": 1}
    assert log.by_method == {"ext:tracker": 2}
    assert len(c.documents) == 4 + 2 + 3


def test_merge_field_rules():
    b, _ = build()
    c = b.result()
    d = by_tracker(c, "2")
    assert d.title == "A Toy Journal Study of Things"  # tracker wins; never the ALL-CAPS one
    assert d.authors == ["Cy Gamma", "Di Delta"]  # whole list from the top-priority source
    assert d.affiliations == ["Toy University", "Example Lab"]  # tracker had none: next source
    assert d.date == "2024-03-05"  # most precise date for the same year
    assert d.pmid == "30000002" and d.dimensions_id == "pub.002" and d.scopus_eid == "2-s2.0-0002"
    assert d.external_ids == {"tracker": "2", "pmcid": "PMC0002"}
    assert d.sources == ["tracker", "scopus", "dimensions", "pubmed"]
    assert d.flags == {"bsai_focus": False, "bsai_mention": True}
    trunc = next(x for x in c.documents if x.scopus_eid == "2-s2.0-0055")
    assert trunc.title == "A Toy Truncated DOI Article" and trunc.dimensions_id == "pub.055"


def test_merge_does_not_merge_different_dois_or_ambiguous_titles():
    b, _ = build()
    c = b.result()
    caps = [d for d in c.documents if normalize_title(d.title) == "a toy journal study of things"]
    assert {d.doi for d in caps} == {"10.1000/toy.2", "10.1000/other.6"}


def test_fuzzy_matching_can_be_disabled():
    _, reports = build(fuzzy=None)
    assert reports[3].by_method == {"doi": 1, "new": 1}


def test_provenance_records_every_source_record():
    b, reports = build()
    c = b.result()
    assert len(c.provenance) == sum(r.n_records for r in reports)
    d = by_tracker(c, "2")
    prov = [p for p in c.provenance if p.doc_id == d.doc_id]
    assert {(p.source, p.match_method) for p in prov} == {
        ("tracker", "new"), ("scopus", "doi"), ("dimensions", "doi"), ("pubmed", "doi")}
    fuzzy = next(p for p in c.provenance if p.match_method == "fuzzy_title")
    assert fuzzy.match_score >= 95 and fuzzy.source_record_id == "30000008"


def test_version_links():
    b, _ = build()
    v = version_links(b.result().documents)
    assert len(v) == 1
    row = v.iloc[0]
    assert row.preprint_doi == "10.48550/arxiv.2301.00001" and row.published_doi == "10.1000/toy.pub5"


def test_ids_are_stable_across_rebuilds_and_new_identifiers(tmp_path):
    b, _ = build()
    first = b.result()
    write_corpus(first, tmp_path / "v1")
    ids_before = {d.external_ids.get("tracker"): d.doc_id for d in first.documents if "tracker" in d.external_ids}

    # Rebuild on top of v1: same records resolve to the same IDs; nothing new.
    b2 = CorpusBuilder(existing=read_corpus(tmp_path / "v1"))
    rep = b2.add(from_table(FX / "tracker.csv", flags=TRACKER_FLAGS), "tracker", "tracker_t2")
    assert rep.n_new == 0
    again = b2.result()
    assert {d.external_ids.get("tracker"): d.doc_id for d in again.documents if "tracker" in d.external_ids} == ids_before
    assert len(again.documents) == len(first.documents)
    d = by_tracker(again, "1")
    assert d.source_batch == ["tracker_t1", "scopus_t1", "log_t1", "tracker_t2"]


# -- IO and config ----------------------------------------------------------------------

@pytest.mark.parametrize("parquet", [False, True])
def test_write_read_roundtrip(tmp_path, parquet):
    if parquet:
        pytest.importorskip("pyarrow")
    b, _ = build()
    c = b.result()
    written = write_corpus(c, tmp_path, parquet=parquet)
    assert written["versions_csv"].exists()
    if not parquet:
        assert not (tmp_path / "documents.parquet").exists()
    back = read_corpus(tmp_path)
    orig = {d.doc_id: d for d in c.documents}
    assert {d.doc_id for d in back.documents} == set(orig)
    for d in back.documents:
        assert d.model_dump() == orig[d.doc_id].model_dump()
    assert len(back.provenance) == len(c.provenance)


def test_build_from_config(tmp_path):
    cfg = tmp_path / "corpus.yaml"
    cfg.write_text(f"""
output: {tmp_path / 'out'}
sources:
  - adapter: tracker
    path: {FX / 'tracker.csv'}
    source_batch: tracker_t1
    options:
      flags:
        bsai_focus: BSAI Focus
        bsai_mention: {{column: Tags, value: BSAI Mention}}
  - adapter: scopus
    path: {FX / 'scopus.csv'}
    source_batch: scopus_t1
""")
    res = build_from_config(cfg)
    assert [r.n_records for r in res.reports] == [4, 4]
    assert (tmp_path / "out" / "documents.csv").exists()
    # second run keeps IDs when pointed at the first
    cfg.write_text(cfg.read_text() + f"keep_ids_from: {tmp_path / 'out'}\n")
    res2 = build_from_config(cfg, write=False)
    assert {d.doc_id for d in res2.corpus.documents} == {d.doc_id for d in res.corpus.documents}


def test_config_errors(tmp_path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("sources:\n  - adapter: nope\n    path: x.csv\n    source_batch: b\n")
    with pytest.raises(ValueError, match="unknown adapter"):
        build_from_config(cfg)
    cfg.write_text("output: x\n")
    with pytest.raises(ValueError, match="sources"):
        build_from_config(cfg)


def test_read_corpus_written_before_a_field_existed(tmp_path):
    """A corpus written by an older schema (no author_ids column) still loads."""
    import pandas as pd

    b, _ = build()
    write_corpus(b.result(), tmp_path, parquet=False)
    df = pd.read_csv(tmp_path / "documents.csv", dtype=str, keep_default_na=False)
    df.drop(columns=["author_ids"]).to_csv(tmp_path / "documents.csv", index=False)
    back = read_corpus(tmp_path)
    assert len(back.documents) == len(b.result().documents)
    assert all(d.author_ids == [] for d in back.documents)


def test_fuzzy_never_merges_titles_differing_in_numbers():
    from greylit.corpus import Document
    from greylit.corpus.adapters import SourceRecord

    b = CorpusBuilder()
    rep = b.add([
        SourceRecord(Document(title="Big data, artificial intelligence and biosecurity on the global stage 1",
                              year=2023), "55"),
        SourceRecord(Document(title="Big data, artificial intelligence and biosecurity on the global stage 2",
                              year=2023), "56"),
        SourceRecord(Document(title="Big data, artifical intelligence and biosecurity on the global stage 2",
                              year=2023), "57"),  # a typo copy of part 2 still matches part 2
    ], "tracker", "t1")
    assert rep.by_method == {"new": 2, "fuzzy_title": 1}
    assert len(b.result().documents) == 2


def test_rebuild_replaces_provenance_of_reingested_batches(tmp_path):
    b, _ = build()
    first = b.result()
    write_corpus(first, tmp_path / "v1")
    b2 = CorpusBuilder(existing=read_corpus(tmp_path / "v1"))
    b2.add(from_table(FX / "tracker.csv", flags=TRACKER_FLAGS), "tracker", "tracker_t1")  # same batch again
    b2.add(from_table(FX / "tracker.csv", flags=TRACKER_FLAGS), "tracker", "tracker_t2")  # a new batch
    prov = b2.result().provenance
    assert sum(p.source_batch == "tracker_t1" for p in prov) == 4  # replaced, not doubled
    assert sum(p.source_batch == "tracker_t2" for p in prov) == 4
    assert len(prov) == len(first.provenance) + 4
