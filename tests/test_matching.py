import numpy as np
import pandas as pd

from greylit.matching import balance, cem, coarsen, k_pairs

SPEC = {"pubs": [0, 5, 20, np.inf], "field": "category"}


def _df():
    return pd.DataFrame({
        "id": list("ABCDEFGH"),
        "pubs": [3, 4, 30, 2, 4, 25, 50, 10],
        "field": ["bio", "bio", "cs", "bio", "bio", "cs", "cs", "law"],
        "t": [1, 1, 1, 0, 0, 0, 0, 0],
    }).set_index("id")


def test_coarsen_bins_categories_maps_missing():
    df = pd.DataFrame({"x": [0, 5, 6, None], "c": ["Education", "Government", None, "Company"]})
    k = coarsen(df, {"x": [0, 5, 10], "c": {"map": {"Company": "Private"}, "default": "Public"}})
    assert k.x.tolist()[:3] == ["(-0.001, 5.0]", "(-0.001, 5.0]", "(5.0, 10.0]"] and k.x.iloc[3] == "missing"
    assert k.c.tolist() == ["Public", "Public", "missing", "Private"]


def test_cem_prunes_and_weights():
    df = _df()
    m = cem(df, df.t == 1, SPEC)
    assert m.matched.to_dict() == {"A": True, "B": True, "C": True, "D": True, "E": True,
                                   "F": True, "G": True, "H": False}
    # strata: bio/(0,5]: 2T,2C ; cs/(20,inf]: 1T,2C. m_T=3, m_C=4
    w = m.cem_weight
    assert w["A"] == 1 and w["H"] == 0
    assert np.isclose(w["D"], (4 / 3) * (2 / 2)) and np.isclose(w["F"], (4 / 3) * (1 / 2))
    assert np.isclose(w[~m.treated & m.matched].sum(), 4)


def test_k_pairs_no_repeats_within_draw_and_reuse_flag():
    df = _df()
    m = cem(df, df.t == 1, SPEC)
    p = k_pairs(m, k=2, seed=1)
    for g, grp in p.groupby("match_group"):
        ctrl = grp[grp.role == "control"].id
        assert ctrl.is_unique and len(ctrl) == 2
    # bio stratum has 2 treated and 2 controls: second treated must reuse
    assert p[(p.role == "control") & p.stratum.str.startswith("(-0.001")].reused.sum() == 2
    assert set(p[p.role == "treated"].id) == {"A", "B", "C"}
    assert k_pairs(m, k=2, seed=1).equals(p)                     # seeded


def test_balance_improves():
    rng = np.random.default_rng(0)
    n = 400
    t = rng.random(n) < 0.3
    pubs = np.where(t, rng.integers(10, 40, n), rng.integers(1, 40, n))
    df = pd.DataFrame({"pubs": pubs, "field": rng.choice(["a", "b"], n), "t": t})
    m = cem(df, df.t, {"pubs": [0, 10, 20, 30, 40], "field": "category"})
    b = balance(m, ["pubs", "field"], spec={"pubs": [0, 10, 20, 30, 40], "field": "category"}).set_index("covariate")
    assert abs(b.loc["pubs", "after"]) < abs(b.loc["pubs", "before"])
    assert b.loc["__L1__", "after"] < 1e-9                       # exact on the coarsened grid


def _researchers():
    rng = np.random.default_rng(3)
    n = 300
    arm = np.array(["control"] * 260 + ["treated"] * 30 + ["coauthor"] * 10)
    return pd.DataFrame({
        "researcher_id": [f"ur.{i}" for i in range(n)], "arm": arm, "career_status": "incumbent",
        "n_pubs_pre": rng.integers(3, 60, n), "top_division_pre": rng.choice([31.0, 46.0], n),
        "ai_share_pre": np.where(arm == "treated", rng.uniform(0, 0.6, n), rng.uniform(0, 0.3, n)),
    })


DESIGN = {"seed": 1, "k": 2, "controls": "arm == 'control' and career_status == 'incumbent'",
          "derive": {"div": {"int_str": "top_division_pre"}, "lp": {"log": "n_pubs_pre"}},
          "groups": {
              "bio": {"treated": "arm == 'treated' and ai_share_pre < 0.2",
                      "spec": {"n_pubs_pre": [2.5, 10, 30, "inf"], "div": "category", "ai_share_pre": [-0.001, 0.1, 0.2]}},
              "co": {"treated": "arm == 'coauthor'", "spec": {"div": "category"}, "k": 1}}}


def test_run_design_and_cli(tmp_path):
    import yaml
    from click.testing import CliRunner

    from greylit.cli import main
    from greylit.matching import run_design
    res = run_design(_researchers(), DESIGN)
    assert set(res) == {"bio", "co"}
    m = res["bio"]["matched"]
    assert set(m[m.treated].researcher_id) <= set(_researchers().query("arm == 'treated'").researcher_id)
    strata = m.loc[m.matched, "stratum"]
    assert strata.str.contains(r"\(30\.0, inf\]").any()                # "inf" parsed from YAML
    assert strata.str.contains(r" \| (?:31|46) \| ").all()                 # int_str: "46", not "46.0"
    assert res["co"]["summary"]["k"] == 1
    (tmp_path / "r.csv").write_text(_researchers().to_csv(index=False))
    (tmp_path / "d.yaml").write_text(yaml.safe_dump(DESIGN))
    r = CliRunner().invoke(main, ["match", "cem", str(tmp_path / "r.csv"), "--design", str(tmp_path / "d.yaml"),
                                  "--out", str(tmp_path / "out")])
    assert r.exit_code == 0, r.output
    cohort = pd.read_csv(tmp_path / "out" / "cohort.csv")
    assert set(cohort.group) == {"bio", "co"} and set(cohort.role) == {"treated", "control"}


def test_run_design_rejects_unknown_transform_and_overlap():
    import pytest

    from greylit.matching import run_design
    with pytest.raises(ValueError, match="unknown transform"):
        run_design(_researchers(), {**DESIGN, "derive": {"x": {"__import__": "os"}}})
    with pytest.raises(ValueError, match="both treated and control"):
        run_design(_researchers(), {**DESIGN, "groups": {"bad": {"treated": "arm == 'control'", "spec": {}}}})


def test_example_design_parses():
    from pathlib import Path

    import yaml
    d = yaml.safe_load(Path("docs/examples/matching.aixbio.yaml").read_text())
    assert set(d["groups"]) == {"bio_origin", "ai_origin", "ai_origin_loose", "coauthor", "bio_origin_division",
                                "bio_origin_title", "ai_origin_title", "bio_origin_any_match", "ai_origin_any_match",
                                "bio_origin_trend", "coauthor_trend",
                                "bio_origin_no_collab", "ai_origin_no_collab"}
    assert "field_group_pre" in d["groups"]["bio_origin"]["spec"]
    assert d["groups"]["ai_origin_loose"]["spec"]["n_pubs_pre"] == [2.5, 10, "inf"]


def test_null_drops_inherited_variable_and_all_missing_balance():
    from greylit.matching import _spec_from_yaml, balance, cem
    assert _spec_from_yaml({"a": [0, 1, "inf"], "b": None}) == {"a": [0, 1, float("inf")]}
    df = pd.DataFrame({"g": ["x", "x", "y", "y"], "v": [float("nan")] * 4})
    m = cem(df, pd.Series([True, False, True, False]), {"g": "category"})
    b = balance(m, ["v"]).set_index("covariate")
    assert pd.isna(b.loc["v", "after"])
