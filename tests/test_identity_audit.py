"""Identity audit: split and conflation proposals, OpenAlex check, accept."""
import json

import pandas as pd
import pytest
from click.testing import CliRunner

from greylit.cli import main
from greylit.identity.audit import (
    _compatible,
    accept,
    collect,
    diagnostics,
    openalex_counts,
    propose,
)


def _a(first, last, rid, orcid=None, org=None):
    a = {"first_name": first, "last_name": last, "researcher_id": rid}
    if orcid:
        a["orcid"] = [orcid]
    if org:
        a["affiliations"] = [{"id": org, "name": org, "country": "US"}]
    return a


def _rec(pid, year, *authors):
    return {"id": pid, "year": year, "authors": list(authors)}


def _records():
    recs = []
    # Thomas / Tom Smith: one person on two IDs, sharing coauthor c1 and an institution.
    for i in range(4):
        recs.append(_rec(f"s{i}", 2017 + i, _a("Thomas", "Smith", "smith1", org="grid.1"), _a("C", "One", "c1")))
    recs.append(_rec("s9", 2019, _a("Tom", "Smith", "smith2", org="grid.1"), _a("C", "One", "c1")))
    # Same surname and initial, but they write a paper together: two people.
    recs.append(_rec("j1", 2018, _a("Jane", "Doe", "doe1", org="grid.2"), _a("Joan", "Doe", "doe2", org="grid.2")))
    # Shared ORCID, different spelling.
    recs.append(_rec("o1", 2018, _a("Ann", "Lee", "lee1", orcid="0000-0001"), _a("C", "Two", "c2")))
    recs.append(_rec("o2", 2019, _a("A", "Lee", "lee2", orcid="0000-0001"), _a("C", "Three", "c3")))
    # Conflated: two ORCIDs, clashing first names, twelve disconnected papers.
    for i in range(12):
        first, orc = ("Jing", "0000-0002") if i % 2 else ("Wei", "0000-0003")
        recs.append(_rec(f"w{i}", 2016 + i % 6, _a(first, "Tian", "tian", orcid=orc), _a("X", f"Co{i}", f"x{i}")))
    # Name variants that are one person: initials, nickname, flipped order, chained.
    for pid, first, last in [("k1", "Oluwasanmi", "Koyejo"), ("k2", "Sanmi", "Koyejo"), ("k3", "O", "Koyejo"),
                             ("l1", "Le", "Cong"), ("l2", "Cong", "Le")]:
        recs.append(_rec(pid, 2018, _a(first, last, "koy" if pid[0] == "k" else "cong"), _a("Z", "Z", "z")))
    return recs


IDS = {"smith1", "smith2", "doe1", "doe2", "lee1", "lee2", "tian", "koy", "cong"}


@pytest.fixture
def audit():
    info = collect(_records(), IDS)
    return info, diagnostics(info)


def test_compatible_first_names():
    assert _compatible("tom", "thomas") and _compatible("doug", "douglas") and _compatible("j", "jing")
    assert _compatible("sanmi", "oluwasanmi") and _compatible("jassi", "jaspreet")
    assert not _compatible("jing", "wei") and not _compatible("o", "sanmi")


def test_diagnostics_name_clash(audit):
    _, diag = audit
    d = diag.set_index("researcher_id")
    assert d.loc["tian", "name_clash"] == "jing/wei" and d.loc["tian", "n_orcids"] == 2
    assert d.loc["tian", "largest_component_share"] < 0.6
    assert d.loc["koy", "name_clash"] == ""      # o ~ oluwasanmi ~ sanmi
    assert d.loc["cong", "name_clash"] == ""     # flipped name order


def test_propose_splits_and_conflations(audit):
    info, diag = audit
    p = propose(info, diag, arms={"smith2": "treated"}).set_index("researcher_id")
    assert p.loc["smith2", "action"] == "merge" and p.loc["smith2", "target"] == "smith1"
    assert p.loc["smith2", "strength"] == "moderate" and p.loc["smith2", "arm"] == "treated"
    assert p.loc["lee2", "target"] == "lee1" or p.loc["lee1", "target"] == "lee2"
    assert "shared_orcid" in p.signals.to_string()
    assert "doe1" not in p.index and "doe2" not in p.index   # co-authors: two people
    assert p.loc["tian", "action"] == "exclude" and p.loc["tian", "strength"] == "strong"
    assert "koy" not in p.index and "cong" not in p.index
    assert p.index[0] == "smith2"                            # treated rows first
    # IDs already in the identity file are not proposed again
    assert "smith2" not in set(propose(info, diag, skip={"smith2"}).researcher_id)


def test_weak_signals_only_on_request():
    recs = [_rec(f"f{i}", 2016 + i % 6, _a("Kim", "Park", "park"), _a("X", f"Co{i}", f"x{i}")) for i in range(12)]
    info = collect(recs, {"park"})
    diag = diagnostics(info)
    assert propose(info, diag).empty
    w = propose(info, diag, include_weak=True)
    assert list(w.strength) == ["weak"] and w.signals[0] == "fragmented_coauthors"


def test_openalex_counts_cache_and_signal(tmp_path, audit):
    calls = []

    def fetch(orcid):
        calls.append(orcid)
        if orcid == "0000-0009":
            return None
        return {"display_name": "Jing Tian", "works_count": 40,
                "counts_by_year": [{"year": 2017, "works_count": 2}, {"year": 2023, "works_count": 9}]}

    oa = openalex_counts(["0000-0002", "0000-0009"], cache_dir=tmp_path, fetch=fetch, min_interval=0)
    assert oa["0000-0002"] == {"oa_name": "Jing Tian", "oa_total": 40, "oa_pre": 2}
    assert oa["0000-0009"]["oa_pre"] is None
    again = openalex_counts(["0000-0002", "0000-0009"], cache_dir=tmp_path, fetch=fetch, min_interval=0)
    assert again == oa and len(calls) == 2                   # second pass read the cache

    info, diag = audit
    oa_lee = {"0000-0001": {"oa_name": "Bruce Lee", "oa_pre": 0, "oa_total": 1}}
    p = propose(info, diag, oa=oa_lee, n_pubs={"lee1": 5, "lee2": 1}).set_index("researcher_id")
    assert {"openalex_count", "openalex_name"} <= set(p.loc["lee1", "signals"].split("+"))


def test_accept_rows(audit):
    info, diag = audit
    p = propose(info, diag)
    p.loc[p.researcher_id == "smith2", ["decision", "reviewer", "notes"]] = ["accept", "NE", "checked CV"]
    p.loc[p.researcher_id == "tian", "decision"] = "Reject"
    cur = pd.DataFrame({"researcher_id": ["old"], "action": ["exclude"], "target": [""], "reason": ["x"]})
    out, rep = accept(p, cur)
    assert list(out.researcher_id) == ["old", "smith2"]
    assert out.reason.iloc[1].endswith("[audit; reviewed by NE] checked CV")
    assert rep["added"] == 1 and rep["rejected"] == 1 and rep["pending"] == len(p) - 2
    again, rep2 = accept(p, out)
    assert len(again) == 2 and rep2["already_present"] == 1
    p.loc[p.researcher_id == "smith2", "reviewer"] = ""
    with pytest.raises(ValueError, match="reviewer"):
        accept(p, cur)
    p.loc[p.researcher_id == "smith2", "decision"] = "maybe"
    with pytest.raises(ValueError, match="decision"):
        accept(p, cur)


def test_cli_audit_and_accept(tmp_path):
    hist = tmp_path / "h.jsonl"
    hist.write_text("\n".join(json.dumps(r) for r in _records()))
    arms = tmp_path / "arms.csv"
    pd.DataFrame({"id": sorted(IDS), "arm": "control"}).to_csv(arms, index=False)
    out = tmp_path / "audit"
    run = CliRunner().invoke
    r = run(main, ["identity", "audit", str(hist), "--arms", str(arms), "--openalex", "none", "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert (out / "diagnostics.csv").exists() and (out / "audit_meta.json").exists()
    p = pd.read_excel(out / "proposals.xlsx", dtype=str).fillna("")
    assert "smith2" in set(p.researcher_id)
    p.loc[p.researcher_id == "smith2", ["decision", "reviewer"]] = ["accept", "NE"]
    p.to_excel(out / "proposals.xlsx", index=False)
    ident = tmp_path / "identity.csv"
    r = run(main, ["identity", "accept", str(out / "proposals.xlsx"), "--identity", str(ident)])
    assert r.exit_code == 0, r.output
    got = pd.read_csv(ident, dtype=str).fillna("")
    assert list(zip(got.researcher_id, got.action, got.target)) == [("smith2", "merge", "smith1")]
    # rerun with --identity: smith2 is no longer proposed
    r = run(main, ["identity", "audit", str(hist), "--arms", str(arms), "--openalex", "none",
                   "--identity", str(ident), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert "smith2" not in set(pd.read_excel(out / "proposals.xlsx", dtype=str).researcher_id)
