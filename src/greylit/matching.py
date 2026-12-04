"""Coarsened exact matching (CEM; Iacus, King & Porro 2012).

Each covariate is coarsened into bins (numeric cut points) or kept as
categories; units are grouped into strata by their combined bin
signature; strata without both treated and control units are pruned.
Two outputs are offered:

- **CEM weights** for every matched unit: treated get 1; controls in
  stratum *s* get ``(m_C / m_T) * (n_T,s / n_C,s)``, so matched controls'
  weights sum to the number of matched controls. These estimate the ATT
  using all matched controls (the standard CEM estimator).
- **k:1 pairs** (``k_pairs``): up to ``k`` controls drawn for each treated
  unit from its stratum, seeded. Within one treated unit's draw there is
  no replacement; across treated units a control may be reused when a
  stratum is thin (flagged ``reused``). Convenient for event-study panels
  that take an unweighted matched cohort with match-group fixed effects.

``balance`` reports standardised mean differences before and after
matching and the multivariate L1 imbalance on the coarsened variables, so
match quality is checked, not assumed.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import pandas as pd

MISSING = "missing"


def coarsen(df: pd.DataFrame, spec: Mapping[str, object]) -> pd.DataFrame:
    """One string column per covariate: the bin label, or ``missing``.

    ``spec`` maps a column to a list of cut points (numeric; bins are
    right-closed, ``(a, b]``, with the first bin including its left
    edge), to ``"category"`` (exact values), or to a dict
    ``{"map": {...}, "default": ...}`` grouping categories."""
    out = pd.DataFrame(index=df.index)
    for col, how in spec.items():
        x = df[col]
        if isinstance(how, list | tuple):
            cut = pd.cut(pd.to_numeric(x, errors="coerce"), bins=list(how), include_lowest=True)
            out[col] = cut.astype(str).where(cut.notna(), MISSING)
        elif isinstance(how, dict):
            mapping, default = how.get("map", {}), how.get("default")
            s = x.astype("string")
            mapped = s.map(lambda v, m=mapping, d=default: m.get(v, d if d is not None else v) if pd.notna(v) else None)
            out[col] = mapped.fillna(MISSING).astype(str)
        elif how == "category":
            out[col] = x.astype("string").fillna(MISSING).astype(str)
        else:
            raise ValueError(f"coarsening for {col!r} must be cut points, 'category' or a map; got {how!r}")
    return out


def cem(df: pd.DataFrame, treated: pd.Series, spec: Mapping[str, object]) -> pd.DataFrame:
    """Match ``df`` rows (``treated`` boolean, aligned) on ``spec``.

    Returns ``df`` plus ``treated``, ``stratum``, ``matched`` and
    ``cem_weight`` (0 when unmatched)."""
    treated = treated.astype(bool).reindex(df.index)
    keys = coarsen(df, spec)
    stratum = keys.apply(lambda r: " | ".join(r.values), axis=1) if len(keys.columns) else pd.Series("", index=df.index)
    out = df.copy()
    out["treated"] = treated
    out["stratum"] = stratum
    counts = pd.crosstab(stratum, treated)
    for col in (True, False):
        if col not in counts:
            counts[col] = 0
    good = counts[(counts[True] > 0) & (counts[False] > 0)]
    out["matched"] = stratum.isin(good.index)
    m_t = int((out.matched & treated).sum())
    m_c = int((out.matched & ~treated).sum())
    w = pd.Series(0.0, index=df.index)
    w[out.matched & treated] = 1.0
    if m_t and m_c:
        ratio = stratum.map(good[True] / good[False])
        w[out.matched & ~treated] = (m_c / m_t) * ratio[out.matched & ~treated]
    out["cem_weight"] = w
    return out


def k_pairs(matched: pd.DataFrame, k: int = 5, *, id_col: str | None = None, seed: int = 2021) -> pd.DataFrame:
    """Long table of k:1 matches from ``cem`` output: one row per treated
    unit (``role`` treated) and per control drawn for it (``role``
    control), with ``match_group`` = the treated unit's ID and ``reused``
    True for a control also drawn for an earlier treated unit."""
    rng = np.random.default_rng(seed)
    ids = matched[id_col] if id_col else pd.Series(matched.index, index=matched.index)
    rows, used = [], set()
    m = matched[matched.matched]
    for s in sorted(m.stratum.unique()):
        g = m[m.stratum == s]
        t_ids = sorted(ids[g.index[g.treated]].astype(str))
        c_ids = sorted(ids[g.index[~g.treated]].astype(str))
        fresh = list(rng.permutation(c_ids))
        for t in t_ids:
            rows.append({"match_group": t, "id": t, "role": "treated", "stratum": s, "reused": False})
            take = [fresh.pop() for _ in range(min(k, len(fresh)))]
            if len(take) < k:  # thin stratum: top up from all its controls, no repeats within this draw
                extra = [c for c in rng.permutation(c_ids) if c not in take][:k - len(take)]
                take += extra
            for c in take:
                rows.append({"match_group": t, "id": c, "role": "control", "stratum": s, "reused": c in used})
                used.add(c)
    return pd.DataFrame(rows, columns=["match_group", "id", "role", "stratum", "reused"])


def balance(matched: pd.DataFrame, covariates: list[str], *, weight: str = "cem_weight",
            spec: Mapping[str, object] | None = None) -> pd.DataFrame:
    """Standardised mean differences (treated minus control, over the
    pooled pre-matching SD) before matching and after (weighted), for
    numeric covariates; for categorical ones, the largest absolute
    difference in category shares. With ``spec``, adds a row
    ``__L1__``: the multivariate L1 imbalance of the coarsened joint
    distribution (0 = identical, 1 = disjoint)."""
    t = matched.treated.astype(bool)
    w = matched[weight] if weight in matched else pd.Series(1.0, index=matched.index)
    rows = []
    for c in covariates:
        x = matched[c]
        num = pd.api.types.is_numeric_dtype(x)
        if num:
            sd = np.sqrt((x[t].var() + x[~t].var()) / 2) or np.nan
            before = (x[t].mean() - x[~t].mean()) / sd
            mt, mc = (t & (w > 0) & x.notna()), (~t & (w > 0) & x.notna())
            after = (np.average(x[mt], weights=w[mt]) - np.average(x[mc], weights=w[mc])) / sd \
                if mt.any() and mc.any() else np.nan
            rows.append({"covariate": c, "kind": "smd", "before": before, "after": after})
        else:
            s = x.astype("string").fillna(MISSING)
            def share(mask, wts, s=s):
                return wts[mask].groupby(s[mask]).sum() / wts[mask].sum()
            ones = pd.Series(1.0, index=matched.index)
            b = (share(t, ones) - share(~t, ones)).abs().max() if t.any() and (~t).any() else np.nan
            mt, mc = (t & (w > 0)), (~t & (w > 0))
            a = (share(mt, w).sub(share(mc, w), fill_value=0)).abs().max() if mt.any() and mc.any() else np.nan
            rows.append({"covariate": c, "kind": "max_share_diff", "before": b, "after": a})
    if spec:
        keys = coarsen(matched, spec).apply(lambda r: " | ".join(r.values), axis=1)
        ones = pd.Series(1.0, index=matched.index)

        def l1(wts, mask_t, mask_c):
            ft = wts[mask_t].groupby(keys[mask_t]).sum() / wts[mask_t].sum()
            fc = wts[mask_c].groupby(keys[mask_c]).sum() / wts[mask_c].sum()
            return 0.5 * ft.sub(fc, fill_value=0).abs().sum()
        mt, mc = (t & (w > 0)), (~t & (w > 0))
        rows.append({"covariate": "__L1__", "kind": "l1", "before": l1(ones, t, ~t),
                     "after": l1(w, mt, mc) if mt.any() and mc.any() else np.nan})
    return pd.DataFrame(rows)


_TRANSFORMS = {
    "log": lambda x: np.log(pd.to_numeric(x, errors="coerce").clip(lower=1)),
    "log1p": lambda x: np.log1p(pd.to_numeric(x, errors="coerce")),
    "int_str": lambda x: pd.to_numeric(x, errors="coerce").map(lambda v: str(int(v)) if pd.notna(v) else None),
}


def _spec_from_yaml(spec: Mapping[str, object]) -> dict:
    """YAML coarsening specs: ``inf`` / ``-inf`` strings become floats; a
    ``null`` entry drops a variable inherited from a merged base spec."""
    out = {}
    for col, how in spec.items():
        if how is None:
            continue
        if isinstance(how, list):
            out[col] = [float(v) if isinstance(v, str) else v for v in how]
        else:
            out[col] = how
    return out


def run_design(researchers: pd.DataFrame, design: Mapping[str, object], *, id_col: str = "researcher_id"
               ) -> dict[str, dict]:
    """Run every matching group in ``design`` (see
    ``docs/examples/matching.aixbio.yaml``) over a researchers table.

    ``design`` has ``controls`` (a pandas query selecting the control
    pool), optional ``derive`` ({new column: {transform: source column}},
    transforms ``log`` (of values clipped at 1), ``log1p`` and ``int_str``
    (floats like 31.0 as the category "31")), optional
    ``k`` and ``seed``, optional ``flags`` (boolean researcher columns from
    an identity file, filled with False when absent), and ``groups``: {name: {treated: query, spec:
    coarsening, k?}}. Returns {name: {"matched", "pairs", "balance",
    "summary"}}."""
    r = researchers.copy()
    for col, how in (design.get("derive") or {}).items():
        (fn, src), = dict(how).items()
        if fn not in _TRANSFORMS:
            raise ValueError(f"derive {col!r}: unknown transform {fn!r}; choose from {sorted(_TRANSFORMS)}")
        r[col] = _TRANSFORMS[fn](r[src])
    for col in design.get("flags") or []:   # identity flags absent without an identity file: all False
        r[col] = r[col].fillna(False).astype(bool) if col in r else False
    r = r.set_index(id_col)
    controls = r.query(design["controls"], engine="python")
    out = {}
    for name, g in design["groups"].items():
        treated = r.query(g["treated"], engine="python")
        overlap = treated.index.intersection(controls.index)
        if len(overlap):
            raise ValueError(f"group {name!r}: {len(overlap)} units are both treated and control")
        spec = _spec_from_yaml(g["spec"])
        d = pd.concat([treated, controls])
        m = cem(d, pd.Series(d.index.isin(treated.index), index=d.index), spec)
        bal_cols = list(g.get("balance") or design.get("balance") or spec)
        b = balance(m, bal_cols, spec=spec)
        k = int(g.get("k", design.get("k", 5)))
        pairs = k_pairs(m, k=k, seed=int(design.get("seed", 2021)))
        n_ctrl = pairs.groupby("match_group").role.apply(lambda s: int((s == "control").sum()))
        summary = {"treated": len(treated), "matched_treated": int((m.matched & m.treated).sum()),
                   "matched_controls": int((m.matched & ~m.treated).sum()),
                   "strata": int(m.loc[m.matched, "stratum"].nunique()), "k": k,
                   "k_distinct_controls": int(pairs.loc[pairs.role == "control", "id"].nunique()),
                   "k_groups_short": int((n_ctrl < k).sum()),
                   "max_abs_balance_after": float(b.loc[b.covariate != "__L1__", "after"].abs().max())}
        out[name] = {"matched": m.reset_index().rename(columns={"index": id_col}), "pairs": pairs,
                     "balance": b, "summary": summary}
    return out
