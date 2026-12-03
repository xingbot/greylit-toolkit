"""Control-population candidates for the treated-vs-control comparison.

Candidates come from a Dimensions ``researcher_counts`` step (see
``greylit.dimensions.pull``): researchers who published in the control
venues before the event period, with their publication counts. This module
labels each candidate:

- ``eligible``: at least ``min_pubs`` publications in the pre-period;
- ``coauthor_pre``: coauthored with a treated researcher *before*
  ``before_year`` on a paper with at most ``max_team`` authors.
  Post-period coauthorship is ignored on purpose: it may itself be an
  effect of the treatment, so excluding on it would select the control on
  the outcome. Large-team papers are ignored because a consortium paper is
  not a working tie;
- ``arm``: ``control`` (eligible, not a coauthor), ``coauthor`` (eligible
  coauthor; kept as a separate spillover arm, not dropped) or
  ``ineligible``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import pandas as pd


def coauthor_ties(records: Iterable[dict], treated: set[str], *, before_year: int = 2022,
                  max_team: int = 10) -> pd.DataFrame:
    """Per non-treated researcher: joint papers with treated researchers
    published before ``before_year`` with at most ``max_team`` authors.
    Columns ``id, n_joint_pre, treated_partners`` (``; ``-joined)."""
    joint: dict[str, int] = {}
    partners: dict[str, set[str]] = {}
    for r in records:
        year = r.get("year")
        if not isinstance(year, int) or year >= before_year:
            continue
        try:
            n_authors = int(r.get("authors_count") or 0)
        except (TypeError, ValueError):
            n_authors = 0
        n_authors = n_authors or len(r.get("authors") or []) or len(r.get("researchers") or [])
        if n_authors > max_team:
            continue
        ids = {x.get("id") for x in r.get("researchers") or [] if isinstance(x, dict)}
        ids |= {a.get("researcher_id") for a in r.get("authors") or [] if isinstance(a, dict)}
        ids -= {None, ""}
        t = ids & treated
        if not t:
            continue
        for o in ids - treated:
            joint[o] = joint.get(o, 0) + 1
            partners.setdefault(o, set()).update(t)
    ids = sorted(joint)
    return pd.DataFrame({"id": ids, "n_joint_pre": [joint[i] for i in ids],
                         "treated_partners": ["; ".join(sorted(partners[i])) for i in ids]},
                        columns=["id", "n_joint_pre", "treated_partners"])


def build_candidates(counts: pd.DataFrame, treated_records: Iterable[dict], treated: set[str], *,
                     min_pubs: int = 3, before_year: int = 2022, max_team: int = 10) -> pd.DataFrame:
    """Label the candidates in ``counts`` (``id`` plus, if counted,
    ``n_pubs``; without it every candidate is treated as eligible and the
    panel's ``career_status`` decides) with
    ``eligible``, ``coauthor_pre``, ``n_joint_pre``, ``treated_partners``
    and ``arm``. Treated researchers are dropped if present."""
    ties = coauthor_ties(treated_records, treated, before_year=before_year, max_team=max_team)
    out = counts[~counts["id"].isin(treated)].merge(ties, on="id", how="left")
    out["n_joint_pre"] = out["n_joint_pre"].fillna(0).astype(int)
    out["treated_partners"] = out["treated_partners"].fillna("")
    if "n_pubs" in out:
        out["eligible"] = out["n_pubs"] >= min_pubs
    else:  # screened by profile only: eligibility is decided in the panel (career_status)
        out["eligible"] = True
    out["coauthor_pre"] = out["n_joint_pre"] > 0
    out["arm"] = "ineligible"
    out.loc[out.eligible & ~out.coauthor_pre, "arm"] = "control"
    out.loc[out.eligible & out.coauthor_pre, "arm"] = "coauthor"
    out.attrs["params"] = {"min_pubs": min_pubs, "before_year": before_year, "max_team": max_team}
    return out


def read_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
