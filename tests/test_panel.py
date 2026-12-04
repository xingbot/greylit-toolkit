import json

import pandas as pd

from greylit.panel import (
    build_fields,
    build_panel,
    build_pubs,
    for_codes,
    is_ai_title,
    read_records,
)


def test_ai_title_rules():
    assert is_ai_title("Large language models and biosecurity")
    assert is_ai_title("Open Problems in Technical AI Governance")
    assert not is_ai_title("Surveillance of AI H5N1 outbreaks in poultry")
    assert not is_ai_title("Highly pathogenic AI in wild birds")
    assert not is_ai_title("Said the bonsai gardener")      # 'ai' inside a word / lower case
    assert not is_ai_title("Gain-of-function policy")
    assert not is_ai_title(None)
    # v2 vocabulary
    assert is_ai_title("Advances and Open Problems in Federated Learning")
    assert is_ai_title("Accurate structure prediction of biomolecular interactions with AlphaFold 3")
    assert is_ai_title("Prototypical Graph Contrastive Learning")
    # deliberately not AI
    assert not is_ai_title("Online learning for medical students during COVID-19")
    assert not is_ai_title("Active learning in bioethics teaching")
    assert not is_ai_title("A diffusion model of policy innovation")
    assert not is_ai_title("Red teaming biosecurity exercises")
    assert not is_ai_title("Predictive models of influenza spread")


def test_for_codes():
    r = {"category_for": [{"id": "80003", "name": "46 Information and Computing Sciences"},
                          {"id": "80127", "name": "4602 Artificial Intelligence"}]}
    assert for_codes(r) == ["46", "4602"]
    assert for_codes({}) == []


def _rec(pid, year, rids, title="x", typ="article", n_authors=None, **kw):
    return {"id": pid, "year": year, "title": title, "type": typ,
            "authors": [{"researcher_id": r} for r in rids] + [{}] * ((n_authors or len(rids)) - len(rids)),
            "times_cited": 2, **kw}


def test_pubs_panel_and_fields(tmp_path):
    recs = [
        _rec("p1", 2018, ["a", "b"], category_for=[{"name": "3202 Clinical Sciences"}]),
        _rec("p2", 2019, ["a", "b"], title="Machine learning for pathogens",
             category_for=[{"name": "4611 Machine Learning"}, {"name": "3207 Medical Microbiology"}]),
        _rec("p3", 2019, ["a", "c"], typ="preprint", funders=[{"name": "Open Philanthropy"}]),
        _rec("p4", 2020, ["a", "b"], acknowledgements="Supported by the Survival and Flourishing Fund."),
        _rec("p5", 2020, ["a", "b"]),
        _rec("p6", 2021, ["a", "b"], n_authors=80),       # big team: no tie
        _rec("p7", 2021, ["a", "b"]),
    ]
    f = tmp_path / "h.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in recs + recs[:1]))  # duplicate dropped
    pubs, auth = build_pubs(read_records([f]))
    assert len(pubs) == 7
    p = pubs.set_index("pub_id")
    assert p.loc["p2", "is_ai_for"] and p.loc["p2", "is_ai_title"]
    assert p.loc["p3", "cg_funded"] and p.loc["p3", "is_preprint"]
    assert p.loc["p4", "funders"] == "sff" and not p.loc["p4", "cg_funded"]
    panel = build_panel(pubs, auth, ["a", "z"], years=(2018, 2021)).set_index(["researcher_id", "year"])
    assert len(panel) == 8                                   # balanced, z all zeros
    assert panel.loc[("z", 2019)].n_pubs == 0 and pd.isna(panel.loc[("z", 2019)].ai_share)
    r19 = panel.loc[("a", 2019)]
    assert (r19.n_pubs, r19.n_preprints, r19.n_pubs_nopreprint, r19.n_ai, r19.n_cg_funded) == (2, 1, 1, 1, 1)
    assert (r19.n_coauthors, r19.n_new_coauthors) == (2, 1)  # b seen in 2018; c new
    assert panel.loc[("a", 2018)].n_new_coauthors == 1
    # 2021: b has 4 prior joint papers (p1, p2, p4, p5) -> repeat; p6 (80 authors) ignored
    r21 = panel.loc[("a", 2021)]
    assert (r21.n_coauthors, r21.n_repeat_coauthors, r21.n_new_coauthors) == (1, 1, 0)
    fields = build_fields(pubs, auth, ["a"])
    assert fields[(fields.year == 2019)].set_index("division").n.to_dict() == {"32": 0.5, "46": 0.5}


def test_covariates_and_cli(tmp_path):
    from click.testing import CliRunner

    from greylit.cli import main
    from greylit.panel import researcher_covariates
    recs = [_rec("p1", 2018, ["a", "b"], category_for=[{"name": "3202 Clinical Sciences"}]),
            _rec("p2", 2019, ["a"], typ="preprint", title="AI for labs"),
            _rec("p3", 2023, ["a", "b"], title="LLMs and biosecurity")]
    h = tmp_path / "h.jsonl"
    h.write_text("\n".join(json.dumps(r) for r in recs))
    pubs, auth = build_pubs(read_records([h]))
    pnl = build_panel(pubs, auth, ["a", "b"], years=(2016, 2025))
    cov = researcher_covariates(pnl, build_fields(pubs, auth, ["a", "b"])).set_index("researcher_id")
    assert cov.loc["a", "n_pubs_pre"] == 2 and cov.loc["a", "ai_share_pre"] == 0.5
    assert cov.loc["a", "preprint_share_pre"] == 0.5 and cov.loc["a", "top_division_pre"] == "32"
    assert cov.loc["b", "first_year_in_data"] == 2018 and cov.loc["b", "last_year_in_data"] == 2023

    (tmp_path / "cand.csv").write_text("id,arm\nb,control\nq,ineligible\n")
    (tmp_path / "treated.csv").write_text("dimensions\na\n")
    out = tmp_path / "panel"
    r = CliRunner().invoke(main, ["panel", "build", str(h), "--arms", str(tmp_path / "cand.csv"),
                                  "--treated", str(tmp_path / "treated.csv"), "--out", str(out)])
    assert r.exit_code == 0, r.output
    res = pd.read_csv(out / "researchers.csv")
    assert dict(zip(res.researcher_id, res.arm)) == {"b": "control", "a": "treated"}
    p = pd.read_csv(out / "panel.csv")
    assert len(p) == 20 and set(p.arm) == {"treated", "control"}
    assert (out / "pubs.parquet").exists()


def test_org_pre_and_profiles(tmp_path):
    from greylit.panel import add_profiles, researcher_covariates
    aff = lambda g: [{"id": g, "name": g}]
    recs = [{"id": f"p{i}", "year": y, "title": "x", "type": "article",
             "authors": [{"researcher_id": "a", "affiliations": aff(g)}]}
            for i, (y, g) in enumerate([(2017, "grid.1"), (2018, "grid.1"), (2019, "grid.2"), (2023, "grid.2"),
                                        (2024, "grid.2")])]
    h = tmp_path / "h.jsonl"
    h.write_text("\n".join(json.dumps(r) for r in recs))
    pubs, auth = build_pubs(read_records([h]))
    pnl = build_panel(pubs, auth, ["a"])
    cov = researcher_covariates(pnl, build_fields(pubs, auth, ["a"]), pubs=pubs, authorships=auth)
    assert cov.set_index("researcher_id").loc["a", "org_pre"] == "grid.1"   # pre-period mode, not current
    res = add_profiles(cov, [{"id": "a", "first_publication_year": 2009}],
                       [{"id": "grid.1", "types": ["Education"], "name": "U", "country_name": "US"}])
    r = res.iloc[0]
    assert (r.career_age, r.org_pre_type, r.org_pre_country) == (12, "Education", "US")


def test_career_status():
    from greylit.panel import career_status
    r = pd.DataFrame({"n_pubs_pre": [5, 2, 0, 0, 0], "first_year_in_data": [2016, 2019, 2023, 2024, None],
                      "first_publication_year": [2005, 2018, 2023, 2010, None]})
    assert list(career_status(r)) == ["incumbent", "thin", "entrant", "possible_id_split", "inactive"]
    assert list(career_status(r.drop(columns="first_publication_year"))) == [
        "incumbent", "thin", "entrant", "entrant", "inactive"]


def test_slim_records_use_authors_count():
    recs = [{"id": "p1", "year": 2019, "title": "x", "type": "article", "authors_count": 120,
             "researchers": [{"id": "a"}, {"id": "b"}]},
            {"id": "p2", "year": 2019, "title": "y", "type": "article", "authors_count": 2,
             "researchers": [{"id": "a"}, {"id": "c"}]}]
    pubs, auth = build_pubs(recs)
    assert list(pubs.n_authors) == [120, 2] and len(auth) == 4
    panel = build_panel(pubs, auth, ["a"], years=(2019, 2019)).iloc[0]
    assert panel.n_coauthors == 1          # the 120-author paper is not a tie


def test_candidates_without_counts():
    from greylit.control import build_candidates
    counts = pd.DataFrame({"id": ["x", "y"]})
    recs = [{"year": 2019, "authors_count": 3, "researchers": [{"id": "t"}, {"id": "x"}]}]
    out = build_candidates(counts, recs, {"t"}).set_index("id")
    assert out.loc["x", "arm"] == "coauthor" and out.loc["y", "arm"] == "control"


def test_write_panel_without_parquet_engine(tmp_path, monkeypatch):
    from greylit.panel import write_panel

    def no_engine(self, *a, **k):
        raise ImportError("no pyarrow")
    monkeypatch.setattr(pd.DataFrame, "to_parquet", no_engine)
    df = pd.DataFrame({"pub_id": ["p1"], "year": [2019]})
    write_panel(tmp_path, df, df, df, df, {})
    assert (tmp_path / "pubs.csv.gz").exists() and (tmp_path / "authorships.csv.gz").exists()
    assert pd.read_csv(tmp_path / "pubs.csv.gz").pub_id.tolist() == ["p1"]


def test_affiliations_survive_overlap_with_slim_histories(tmp_path):
    """A venue paper that is also in the slim histories must keep the
    venue copy's affiliation for org_pre."""
    from click.testing import CliRunner

    from greylit.cli import main
    slim = [{"id": "p1", "year": 2019, "title": "x", "type": "article", "authors_count": 2,
             "researchers": [{"id": "c"}, {"id": "d"}]},
            {"id": "p2", "year": 2020, "title": "y", "type": "article", "authors_count": 1,
             "researchers": [{"id": "c"}]}]
    venue = [{"id": "p1", "year": 2019, "authors": [
        {"researcher_id": "c", "affiliations": [{"id": "grid.7"}]}, {"researcher_id": "d"}]}]
    (tmp_path / "h.jsonl").write_text("\n".join(json.dumps(r) for r in slim))
    (tmp_path / "v.jsonl").write_text("\n".join(json.dumps(r) for r in venue))
    (tmp_path / "arms.csv").write_text("id,arm\nc,control\n")
    r = CliRunner().invoke(main, ["panel", "build", str(tmp_path / "h.jsonl"), "--arms", str(tmp_path / "arms.csv"),
                                  "--affiliations", str(tmp_path / "v.jsonl"), "--out", str(tmp_path / "out")])
    assert r.exit_code == 0, r.output
    res = pd.read_csv(tmp_path / "out" / "researchers.csv")
    assert res.org_pre.tolist() == ["grid.7"]


def test_versions_collapse_once_in_first_year():
    from greylit.panel import assign_versions
    t = "Strengthening nucleic acid biosecurity screening against generative protein design tools"
    recs = [_rec("pre", 2023, ["a", "b"], title=t, typ="preprint"),
            _rec("pub", 2024, ["a", "b"], title=t + ".", category_for=[{"name": "3101 Biochemistry"}]),
            _rec("cor", 2025, ["a"], title="Author Correction: " + t),
            _rec("old", 2016, ["a"], title=t),                      # same title 7 years earlier: separate work
            _rec("i1", 2024, ["a"], title="Introduction"), _rec("i2", 2024, ["a"], title="Introduction")]
    pubs, auth = build_pubs(recs)
    w = pubs.set_index("pub_id").work_id
    assert w["pub"] == w["cor"] == "pre" and w["old"] == "old" and w["i1"] != w["i2"]
    panel = build_panel(pubs, auth, ["a"], years=(2016, 2025)).set_index("year")
    assert panel.loc[2023, "n_pubs"] == 1 and panel.loc[2024, "n_pubs"] == 2   # two "Introduction"s only
    assert panel.loc[2024, "n_records"] == 3 and panel.loc[2023, "n_preprints"] == 0  # published later
    assert assign_versions(pubs.drop(columns="title")).work_id.equals(pubs.pub_id)
    f = build_fields(pubs, auth, ["a"])
    assert f[f.year == 2023].division.tolist() == ["31"]                     # FoR from the published version


def test_rcr_and_field_groups():
    from greylit.panel import researcher_covariates
    t = "A long enough title about pathogen surveillance methods"
    recs = [
        _rec("p1", 2018, ["a"], relative_citation_ratio=2.0, category_for=[{"name": "3107 Microbiology"}]),
        _rec("p2", 2019, ["a"], relative_citation_ratio=1.0, category_for=[{"name": "3207 Medical Microbiology"}]),
        _rec("p3", 2019, ["a"], category_for=[{"name": "4206 Public Health"}]),          # no RCR
        _rec("pre", 2020, ["a"], title=t, typ="preprint", category_for=[{"name": "4206 Public Health"}]),
        _rec("pub", 2021, ["a"], title=t, relative_citation_ratio=4.0,
             category_for=[{"name": "4206 Public Health"}]),                             # same work
        _rec("p4", 2017, ["a"], category_for=[{"name": "3107 Microbiology"}]),
        _rec("p5", 2017, ["a"], category_for=[{"name": "3207 Medical Microbiology"}]),
        _rec("p6", 2017, ["a"], category_for=[{"name": "4206 Public Health"}]),
        _rec("q1", 2019, ["b"], category_for=[{"name": "4611 Machine Learning"}]),
    ]
    pubs, auth = build_pubs(recs)
    assert pubs.rcr.dtype == float and pubs.rcr.isna().sum() == 6
    panel = build_panel(pubs, auth, ["a", "b"], years=(2016, 2021))
    assert panel.loc[panel.researcher_id == "a", "n_with_rcr"].sum() == 3   # the work's RCR counted once
    fields = build_fields(pubs, auth, ["a", "b"])
    cov = researcher_covariates(panel, fields).set_index("researcher_id")
    assert cov.loc["a", "rcr_mean_pre"] == (2.0 + 1.0 + 4.0) / 3
    assert cov.loc["a", "rcr_coverage_pre"] == 3 / 7
    assert pd.isna(cov.loc["b", "rcr_mean_pre"])
    # top division is 42 (3 works) but 31 + 32 (2 + 2) together make life_biomed the group
    assert cov.loc["a", "top_division_pre"] == "42"
    assert cov.loc["a", "field_group_pre"] == "life_biomed"
    assert cov.loc["b", "field_group_pre"] == "computing"


def test_ai_title_v3_and_ml_methods():
    from greylit.panel import is_ml_method_title
    assert not is_ai_title("Procedural Justice and Street-Level Bureaucrats in Prompting Citizens to Act as Vigilantes")
    assert is_ai_title("Prompt engineering for clinical question answering")
    assert not is_ai_title("Insights into psychosis risk: impaired reinforcement learning in a behavioral task")
    assert is_ai_title("Deep reinforcement learning for sepsis treatment in ICU patients")   # other AI term
    assert is_ai_title("Multi-agent reinforcement learning for smart grids")
    assert is_ml_method_title("Comparison of Random Forest and Gradient Boosting Machine Models")
    assert is_ml_method_title("Groundwater level with ANFIS, SVM, and ANN")
    assert is_ml_method_title("Low-cost object detection models for traffic control devices")
    assert not is_ml_method_title("Ann Arbor case study of vaccine uptake")          # 'Ann' the name
    assert not is_ml_method_title("A decision tree for outbreak response")
    assert not is_ai_title("Comparison of Random Forest and Gradient Boosting Machine Models")  # ML method only


def test_main_ai_measure_is_title_flag():
    recs = [_rec("p1", 2019, ["a"], title="Scheduling jobs with deterioration effect",
                 category_for=[{"name": "4602 Artificial Intelligence"}]),
            _rec("p2", 2019, ["a"], title="Large language models and biosecurity"),
            _rec("p3", 2019, ["a"], title="Random forests for outbreak detection")]
    pubs, auth = build_pubs(recs)
    row = build_panel(pubs, auth, ["a"], years=(2019, 2019)).iloc[0]
    assert (row.n_ai, row.n_ai_for, row.n_ai_any, row.n_ml_method) == (1, 1, 2, 1)


def test_late_pre_ai_share():
    from greylit.panel import researcher_covariates
    recs = [_rec("p1", 2017, ["a"], title="Gain-of-function policy review"),
            _rec("p2", 2020, ["a"], title="Large language models and biosecurity"),
            _rec("p3", 2021, ["a"], title="Pathogen surveillance in practice"),
            _rec("q1", 2017, ["b"], title="Vaccine trial governance")]
    pubs, auth = build_pubs(recs)
    panel = build_panel(pubs, auth, ["a", "b"], years=(2016, 2021))
    cov = researcher_covariates(panel, build_fields(pubs, auth, ["a", "b"])).set_index("researcher_id")
    assert cov.loc["a", "ai_share_late_pre"] == 0.5 and cov.loc["a", "n_pubs_late_pre"] == 2
    assert pd.isna(cov.loc["b", "ai_share_late_pre"])


def test_identity_corrections(tmp_path):
    from click.testing import CliRunner

    from greylit.cli import main
    from greylit.panel import apply_identity, read_identity
    recs = [_rec("p1", 2018, ["t1", "c"]), _rec("p2", 2019, ["t1b", "c"]), _rec("p3", 2019, ["t1b"]),
            _rec("p4", 2018, ["bad"]), _rec("p5", 2019, ["bad"]), _rec("p6", 2020, ["bad"]),
            _rec("p7", 2017, ["e"]), _rec("p8", 2018, ["e"]), _rec("p9", 2019, ["e"]),
            _rec("p10", 2019, ["t1", "t1b"])]                       # both IDs on one paper: counted once
    idf = tmp_path / "identity.csv"
    idf.write_text("researcher_id,action,target,reason\n"
                   "t1b,merge,t1,same person split across IDs\n"
                   "bad,exclude,,conflated profile\n"
                   "e,flag,trigger_author,trigger-event author\n")
    ident = read_identity(idf)
    pubs, auth = build_pubs(recs)
    arms = pd.DataFrame({"id": ["t1", "t1b", "bad", "e", "c"], "arm": ["treated"] * 4 + ["control"]})
    a2, ar2, flags = apply_identity(auth, arms, ident)
    assert set(ar2.id) == {"t1", "e", "c"} and flags == {"trigger_author": {"e"}}
    assert (a2.researcher_id == "t1").sum() == 4 and not (a2.researcher_id == "t1b").any()
    hist = tmp_path / "h.jsonl"
    hist.write_text("\n".join(json.dumps(r) for r in recs))
    armsf = tmp_path / "arms.csv"
    arms.to_csv(armsf, index=False)
    out = tmp_path / "panel"
    res = CliRunner().invoke(main, ["panel", "build", str(hist), "--arms", str(armsf), "--identity", str(idf),
                                    "--years", "2016", "2021", "--out", str(out)])
    assert res.exit_code == 0, res.output
    r = pd.read_csv(out / "researchers.csv").set_index("researcher_id")
    assert r.loc["t1", "n_pubs_pre"] == 4 and "bad" not in r.index
    assert bool(r.loc["e", "trigger_author"]) and not bool(r.loc["t1", "trigger_author"])
    assert json.loads((out / "panel_meta.json").read_text())["identity"]["merge"] == 1


def test_identity_rejects_bad_rows(tmp_path):
    import pytest

    from greylit.panel import read_identity
    f = tmp_path / "i.csv"
    f.write_text("researcher_id,action,target\nx,rename,y\n")
    with pytest.raises(ValueError, match="unknown identity actions"):
        read_identity(f)


def test_aixbio_flag():
    from greylit.panel import is_aixbio_title, is_biosec_title
    assert is_aixbio_title("A machine learning toolkit for genetic engineering attribution to facilitate biosecurity")
    assert is_aixbio_title("Can large language models democratize access to dual-use biotechnology?")
    assert is_aixbio_title("Machine Learning in the Countering Weapons of Mass Destruction Fight")
    assert not is_aixbio_title("Deep learning for pathogen detection in wastewater")        # AI in biology, not security
    assert not is_aixbio_title("Biosafety cabinet airflow in BSL-3 laboratories")           # biosecurity, not AI
    assert is_biosec_title("Gain-of-function research oversight") and not is_biosec_title("Prescription drug misuse")
    recs = [_rec("p1", 2020, ["a"], title="Large language models and biological misuse risk"),
            _rec("p2", 2020, ["a"], title="Biosecurity norms in synthetic biology")]
    pubs, auth = build_pubs(recs)
    row = build_panel(pubs, auth, ["a"], years=(2020, 2020)).iloc[0]
    assert (row.n_ai, row.n_biosec, row.n_aixbio) == (1, 1, 1)
