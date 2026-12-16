"""Funding ties: seeding from acknowledgements, the check, panel measures."""
import json

import pandas as pd
import pytest

from greylit.funding.ties import (
    COLUMNS,
    active_years,
    check_ties,
    load_checked,
    pubs_with_ties,
    read_ties,
    seed_from_records,
    tie_covariates,
    tie_panel,
)


def _a(first, last, rid):
    return {"first_name": first, "last_name": last, "researcher_id": rid}


AUTHORS = [_a("Ethan C.", "Alley", "alley"), _a("Grigory", "Khimulya", "gk"), _a("Andrew Bo", "Liu", "liu"),
           _a("Kevin M.", "Esvelt", "esvelt"), _a("Natasha I.", "Edman", "edman"), _a("David", "Baker", "baker")]


def _rec(pid, year, ack, authors=AUTHORS, **kw):
    return {"id": pid, "year": year, "title": "t", "acknowledgements": ack, "authors": authors, **kw}


def test_seed_assigns_authors_by_subject_and_parenthesis():
    recs = [
        _rec("p1", 2020, "We thank A. Snyder-Beattie for discussion. E.C.A. and G.K. were supported by the Center "
                         "for Effective Altruism. A.B.L. was supported by NIH training grant 2T32HG002295-16."),
        _rec("p2", 2020, "This work was supported by gifts from the Reid Hoffman Foundation and the Open "
                         "Philanthropy Project (to K.M.E.)."),
        _rec("p3", 2021, "Funded by the Audacious Project (D.B.), the Open Philanthropy Project Improving Protein "
                         "Design Fund (N.I.E., D.B.), and HHMI (E.C.A.)."),
        _rec("p4", 2024, "We are grateful for financial support from the Open Philanthropy Project (to MIT and "
                         "SecureBio)."),
        _rec("p5", 2020, "E.C.A. was supported by the Center for Effective Altruism.", doi="10.1/x"),  # same year
    ]
    s = seed_from_records(recs)
    got = {(r.researcher_id, r.funder, r.start_year) for r in s.itertuples() if r.researcher_id}
    assert got == {("alley", "cea", 2020), ("gk", "cea", 2020), ("esvelt", "coefficient_giving", 2020),
                   ("edman", "coefficient_giving", 2021), ("baker", "coefficient_giving", 2021)}
    assert "liu" not in set(s.researcher_id)                       # NIH is not a tracked funder
    alley = s[(s.researcher_id == "alley")].iloc[0]
    assert alley.pub_id == "p1; p5" and alley.proposed_by == "auto: subject of statement"
    loose = s[s.researcher_id == ""]
    assert list(loose.pub_id) == ["p4"] and "assign or reject" in loose.iloc[0].proposed_by
    assert loose.iloc[0].tie_type == "institutional" and "Kevin M. Esvelt (esvelt)" in loose.iloc[0].notes
    assert set(s[s.researcher_id != ""].tie_type) == {"stated"}
    assert list(s.tie_id) == [f"T{i:04d}" for i in range(1, len(s) + 1)]
    assert set(COLUMNS) <= set(s.columns)
    # restricted to study researchers
    only = seed_from_records(recs, researcher_ids={"esvelt"})
    assert set(only.researcher_id) - {""} == {"esvelt"}


def _ties(tmp_path, rows):
    df = pd.DataFrame(rows)
    for c in COLUMNS:
        if c not in df:
            df[c] = ""
    p = tmp_path / "ties.csv"
    df.to_csv(p, index=False)
    return p


ROW = {"tie_id": "T1", "researcher_id": "a", "funder": "Open Philanthropy", "tie_type": "stated",
       "start_year": 2019, "end_year": 2020, "coder": "NB", "checked_by": "XY", "check": "confirmed"}


def test_read_and_check(tmp_path):
    t = read_ties(_ties(tmp_path, [ROW, {**ROW, "tie_id": "T2", "researcher_id": "b", "tie_type": "Institutional",
                                         "funder": "coefficient giving", "end_year": ""}]))
    assert set(t.funder_key) == {"coefficient_giving"} and t.end_year.isna().sum() == 1
    assert check_ties(t)["status"] == "passed"
    with pytest.raises(ValueError, match="tie_type"):
        read_ties(_ties(tmp_path, [{**ROW, "tie_type": "vibes"}]))
    with pytest.raises(ValueError, match="start_year after end_year"):
        read_ties(_ties(tmp_path, [{**ROW, "start_year": 2022}]))
    bad = read_ties(_ties(tmp_path, [
        {**ROW, "tie_id": "T1", "check": ""},
        {**ROW, "tie_id": "T2", "checked_by": "nb"},                    # own coder
        {**ROW, "tie_id": "T3", "start_year": ""},                      # undatable
        {**ROW, "tie_id": "T4", "researcher_id": ""},
        {**ROW, "tie_id": "T5", "check": "revise"},
        {**ROW, "tie_id": "T6", "researcher_id": "", "coder": "", "check": "rejected"}]))   # fine
    rep = check_ties(bad)
    assert rep["status"] == "needs_review"
    txt = " | ".join(rep["problems"])
    for frag in ("not checked: T1", "own coder: T2", "start_year (undatable): T3", "without a researcher_id: T4",
                 "revise: T5"):
        assert frag in txt
    assert "T6" not in txt


def test_load_checked_gate(tmp_path):
    p = _ties(tmp_path, [ROW, {**ROW, "tie_id": "T2", "researcher_id": "b", "check": ""}])
    with pytest.raises(ValueError, match="not passed the check"):
        load_checked(p)
    use, rep = load_checked(p, allow_unchecked=True)
    assert set(use.researcher_id) == {"a", "b"} and rep["status"] == "needs_review"


def test_panel_measures(tmp_path):
    t = read_ties(_ties(tmp_path, [
        ROW,                                                                         # a: stated 2019-20
        {**ROW, "tie_id": "T2", "researcher_id": "b", "tie_type": "network", "start_year": 2021, "end_year": ""},
        {**ROW, "tie_id": "T3", "researcher_id": "c", "tie_type": "institutional", "start_year": 2023,
         "end_year": 2023}]))
    act = active_years(t, (2016, 2024))
    assert sorted(act[act.researcher_id == "b"].year) == [2021, 2022, 2023, 2024]       # open end
    tp = tie_panel(t, (2016, 2024)).set_index(["researcher_id", "year"])
    assert tp.loc[("a", 2019), "tie_stated"] and not tp.loc[("b", 2022), "tie_stated"]
    cov = tie_covariates(t, (2016, 2024), (2016, 2021)).set_index("researcher_id")
    assert cov.loc["a", "tie_stated_pre"] and cov.loc["b", "tie_network_pre"] and not cov.loc["c", "tie_any_pre"]
    assert cov.loc["c", "first_tie_year_any"] == 2023 and pd.isna(cov.loc["b", "first_tie_year_stated"])
    pubs = pd.DataFrame({"pub_id": ["x", "y", "z"], "year": [2020, 2018, 2023]})
    auth = pd.DataFrame({"pub_id": ["x", "x", "y", "z"], "researcher_id": ["a", "d", "a", "c"]})
    p = pubs_with_ties(pubs, auth, t, (2016, 2024)).set_index("pub_id")
    assert p.loc["x", "tied_stated"] and not p.loc["y", "tied_any"]     # 2018: before a's tie began
    assert p.loc["z", "tied_any"] and not p.loc["z", "tied_stated"]


def test_cli_seed_check_and_panel(tmp_path):
    from click.testing import CliRunner

    from greylit.cli import main

    def rec(pid, year, rids, ack=""):
        return {"id": pid, "year": year, "title": "x", "type": "article", "times_cited": 0, "acknowledgements": ack,
                "authors": [{"researcher_id": r, "first_name": r.upper(), "last_name": "Zed"} for r in rids]}
    recs = [rec("p1", 2019, ["a"], "A.Z. was supported by Open Philanthropy."), rec("p2", 2020, ["a", "b"]),
            rec("p3", 2018, ["b"]), rec("p4", 2017, ["b"]), rec("p5", 2016, ["a"])]
    h = tmp_path / "h.jsonl"
    h.write_text("\n".join(json.dumps(r) for r in recs))
    arms = tmp_path / "arms.csv"
    pd.DataFrame({"id": ["a", "b"], "arm": ["treated", "control"]}).to_csv(arms, index=False)
    run = CliRunner().invoke
    r = run(main, ["ties", "seed", str(h), "--arms", str(arms), "--out", str(tmp_path / "seed.xlsx")])
    assert r.exit_code == 0, r.output
    seed = pd.read_excel(tmp_path / "seed.xlsx", dtype=str).fillna("")
    assert list(seed.researcher_id) == ["a"]
    seed[["coder", "checked_by", "check"]] = ["NB", "XY", "confirmed"]
    seed.to_excel(tmp_path / "seed.xlsx", index=False)
    r = run(main, ["ties", "check", str(tmp_path / "seed.xlsx")])
    assert r.exit_code == 0 and "status: passed" in r.output, r.output
    r = run(main, ["panel", "build", str(h), "--arms", str(arms), "--ties", str(tmp_path / "seed.xlsx"),
                   "--years", "2016", "2021", "--out", str(tmp_path / "o")])
    assert r.exit_code == 0, r.output
    res = pd.read_csv(tmp_path / "o" / "researchers.csv").set_index("researcher_id")
    assert bool(res.loc["a", "tie_stated_pre"]) and not bool(res.loc["b", "tie_any_pre"])
    pnl = pd.read_csv(tmp_path / "o" / "panel.csv")
    assert pnl[pnl.tie_stated].researcher_id.unique().tolist() == ["a"]
    meta = json.loads((tmp_path / "o" / "panel_meta.json").read_text())
    assert meta["ties"]["status"] == "passed" and meta["ties"]["confirmed"] == 1
    r = run(main, ["ties", "template", "--out", str(tmp_path / "t.csv")])
    assert list(pd.read_csv(tmp_path / "t.csv").columns) == COLUMNS


def test_seed_accents_and_acknowledges():
    authors = [_a("José", "Hernández-Orallo", "jho"), _a("Edward S.", "Boyden", "esb"), _a("Sean", "Ó hÉigeartaigh", "soh")]
    recs = [_rec("q1", 2022, "JHO and SOH are funded by the Future of Life Institute, FLI, under grant RFP2-152.",
                 authors=authors),
            _rec("q2", 2019, "E.S.B. acknowledges funding by John Doerr, the Open Philanthropy Project, NIH.",
                 authors=authors)]
    got = {(r.researcher_id, r.funder) for r in seed_from_records(recs).itertuples()}
    assert got == {("jho", "fli"), ("soh", "fli"), ("esb", "coefficient_giving")}


def test_low_confidence(tmp_path):
    t = read_ties(_ties(tmp_path, [
        ROW,                                                                         # a: stated, high
        {**ROW, "tie_id": "T2", "researcher_id": "b", "tie_type": "institutional", "confidence": "Low",
         "start_year": 2018, "end_year": 2021},
        {**ROW, "tie_id": "T3", "researcher_id": "c", "tie_type": "stated", "confidence": "low",
         "start_year": 2020, "end_year": 2020}]))
    assert list(t.confidence) == ["high", "low", "low"]                              # blank = high
    assert check_ties(t)["low_confidence"] == 2
    with pytest.raises(ValueError, match="confidence"):
        read_ties(_ties(tmp_path, [{**ROW, "confidence": "maybe"}]))
    tp = tie_panel(t, (2016, 2024)).set_index(["researcher_id", "year"])
    assert tp.loc[("a", 2019), "tie_any"] and tp.loc[("a", 2019), "tie_any_incl_low"]
    assert not tp.loc[("b", 2019), "tie_any"] and tp.loc[("b", 2019), "tie_any_incl_low"]
    assert not tp.loc[("c", 2020), "tie_stated"]                                     # low stated: not strict
    cov = tie_covariates(t, (2016, 2024), (2016, 2021)).set_index("researcher_id")
    assert not cov.loc["b", "tie_any_pre"] and cov.loc["b", "tie_any_pre_incl_low"]
    assert not cov.loc["c", "tie_stated_pre"] and pd.isna(cov.loc["c", "first_tie_year_any"])
    pubs = pd.DataFrame({"pub_id": ["x"], "year": [2019]})
    p = pubs_with_ties(pubs, pd.DataFrame({"pub_id": ["x"], "researcher_id": ["b"]}), t, (2016, 2024))
    assert not p.tied_any.iloc[0] and p.tied_any_incl_low.iloc[0]
