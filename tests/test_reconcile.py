"""Tests for greylit.corpus.reconcile and the `greylit corpus` CLI."""

from pathlib import Path

from click.testing import CliRunner

from greylit.cli import main
from greylit.corpus import (
    CorpusBuilder,
    DocType,
    Document,
    build_from_config,
    from_dimensions,
    from_extraction_log,
    from_scopus,
    from_table,
    reconcile,
    write_corpus,
    write_report,
)
from greylit.corpus.adapters import SourceRecord
from greylit.corpus.reconcile import coverage_table, year_anomalies

FX = Path(__file__).parent / "fixtures" / "corpus"
FLAGS = {"bsai_focus": "BSAI Focus"}


def fixture_corpus():
    b = CorpusBuilder()
    b.add(from_table(FX / "tracker.csv", flags=FLAGS), "tracker", "t1")
    b.add(from_scopus(FX / "scopus.csv"), "scopus", "s1")
    b.add(from_dimensions(FX / "dimensions.csv"), "dimensions", "d1")
    b.add(from_extraction_log(FX / "extraction_log.csv"), "extraction_log", "l1")
    return b.result()


def synthetic(years_by_source: dict[str, dict[int, int]], doc_type=DocType.JOURNAL):
    """Corpus where source S holds the first n of the documents of year Y,
    for each (S, Y, n). Documents are shared across sources by DOI."""
    b = CorpusBuilder(fuzzy_threshold=None)
    for src, years in years_by_source.items():
        recs = [SourceRecord(Document(title=f"Doc {y}-{i}", year=y, doi=f"10.1/{y}.{i}", doc_type=doc_type), None)
                for y, n in years.items() for i in range(n)]
        b.add(recs, src, src)
    return b.result()


def test_gaps_against_tracker():
    c = fixture_corpus()
    rep = reconcile(c, reference="tracker", min_expected=1)
    gaps = rep.gaps
    # tracker 1 (report) and 3 (magazine) aren't in Dimensions; 2 and 4 are
    missing_dims = set(gaps.loc[gaps.missing_from == "dimensions", "title"])
    assert missing_dims == {"Toy Report on Example Risks | Example Institute", "Toy Magazine Piece"}
    # the extraction log only covers grey literature: expect only grey_lit there
    rep2 = reconcile(c, reference="tracker", doc_types={"extraction_log": ["grey_lit"]})
    assert set(rep2.gaps.loc[rep2.gaps.missing_from == "extraction_log", "title"]) == set()
    assert any(line.startswith("scopus: holds") for line in rep.summary)


def test_flag_reference_and_coverage_shares():
    c = fixture_corpus()
    cov = coverage_table(c, reference="tracker", flag="bsai_focus")
    allrows = cov[cov.doc_type == "all"]
    # bsai_focus docs: tracker 1 (2023) and 3 (2022); scopus holds 1, dimensions neither
    s = allrows[allrows.source == "scopus"].set_index("year")
    assert s.loc[2023, "share"] == 1.0 and s.loc[2022, "share"] == 0.0
    assert set(cov.source) == {"scopus", "dimensions", "extraction_log"}  # reference excluded


def test_missing_year_and_coverage_drop_detected():
    full = {y: 10 for y in range(2015, 2023)}
    c = synthetic({
        "tracker": full,
        "scopus": {**{y: 9 for y in range(2015, 2023)}, 2019: 0},  # 2019 batch missing
        "dimensions": {**{y: 10 for y in range(2015, 2023)}, 2021: 3},  # 2021 mostly missing
    })
    an = year_anomalies(coverage_table(c, reference="tracker"), c)
    got = {(r.kind, r.source, r.year) for r in an.itertuples()}
    assert ("missing_year", "scopus", 2019) in got
    assert ("coverage_drop", "dimensions", 2021) in got
    assert not any(k == "corpus_dip" for k, _, _ in got)
    assert "2019" in an[an.kind == "missing_year"].detail.iloc[0]


def test_corpus_dip_detected_when_year_missing_everywhere():
    years = {y: (1 if y == 2020 else 20) for y in range(2014, 2026)}
    c = synthetic({"scopus": years, "dimensions": years})
    an = year_anomalies(coverage_table(c), c)
    dips = an[an.kind == "corpus_dip"]
    assert list(dips.year) == [2020]


def test_small_cells_and_edges_of_active_range_ignored():
    c = synthetic({
        "tracker": {2010: 2, 2011: 10, 2012: 10, 2013: 10},
        "scopus": {2010: 0, 2011: 9, 2012: 9, 2013: 9},  # 2010 has < min_expected docs
        "pubmed": {2012: 10, 2013: 10},  # starts later: 2011 is outside its active range
    })
    an = year_anomalies(coverage_table(c, reference="tracker"), c, min_expected=5)
    assert an.empty


def test_match_review_lists_fuzzy_matches(tmp_path):
    from greylit.corpus import from_pubmed

    b = CorpusBuilder()
    b.add(from_dimensions(FX / "dimensions.csv"), "dimensions", "d1")
    b.add(from_pubmed(FX / "pubmed.csv"), "pubmed", "p1")
    rep = reconcile(b.result())
    assert list(rep.match_review.match_method) == ["fuzzy_title"]
    assert rep.match_review.source_record_id.iloc[0] == "30000008"
    written = write_report(rep, tmp_path)
    assert set(written) == {"coverage", "gaps", "year_anomalies", "match_review", "summary"}
    assert "| year |" in written["summary"].read_text()


def test_config_checks_run_after_build(tmp_path):
    cfg = tmp_path / "corpus.yaml"
    cfg.write_text(f"""
output: {tmp_path / 'out'}
sources:
  - {{adapter: tracker, path: {FX / 'tracker.csv'}, source_batch: t1, options: {{flags: {{bsai_focus: BSAI Focus}}}}}}
  - {{adapter: scopus, path: {FX / 'scopus.csv'}, source_batch: s1}}
checks:
  - name: focus
    reference: tracker
    flag: bsai_focus
""")
    res = build_from_config(cfg)
    assert set(res.checks) == {"focus"}
    assert (tmp_path / "out" / "reconciliation" / "focus" / "gaps.csv").exists()


def test_cli_build_and_check(tmp_path):
    c = fixture_corpus()
    write_corpus(c, tmp_path / "corpus")
    runner = CliRunner()
    ok = runner.invoke(main, ["corpus", "check", str(tmp_path / "corpus"), "--reference", "tracker",
                              "--expect", "extraction_log=grey_lit", "--min-expected", "1",
                              "--out", str(tmp_path / "rep")])
    assert ok.exit_code == 0, ok.output
    assert "Reference set: source=tracker" in ok.output
    assert (tmp_path / "rep" / "summary.md").exists()
    failing = runner.invoke(main, ["corpus", "check", str(tmp_path / "corpus"), "--reference", "tracker",
                                   "--fail-on-gaps"])
    assert failing.exit_code == 1
    bad = runner.invoke(main, ["corpus", "check", str(tmp_path / "corpus"), "--expect", "nonsense"])
    assert bad.exit_code != 0 and "SOURCE=TYPE" in bad.output
