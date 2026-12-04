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
