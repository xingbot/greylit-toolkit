"""Stance coding: automated coding (mocked API), review checkpoints, panel gate."""
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from greylit.stance import (
    candidates,
    code_records,
    cohen_kappa,
    load_codebook,
    merge_reviews,
    read_final,
    review_sheet,
    system_prompt,
    write_final,
)

CODEBOOK = "docs/examples/stance_codebook.yaml"


class FakeClient:
    """Stands in for anthropic.Anthropic(): replies by title keyword."""

    def __init__(self):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        text = kw["messages"][0]["content"]
        if "REFUSE" in text:
            return SimpleNamespace(stop_reason="refusal", content=[], model=kw["model"])
        if "GARBLE" in text:
            return SimpleNamespace(stop_reason="end_turn", model=kw["model"],
                                   content=[SimpleNamespace(type="text", text="not json")])
        code = "threat" if "misuse" in text else "defence"
        body = json.dumps({"code": code, "confidence": 0.9, "rationale": "keyword"})
        return SimpleNamespace(stop_reason="end_turn", model=kw["model"],
                               content=[SimpleNamespace(type="text", text=body)])


def _records():
    return pd.DataFrame({"pub_id": ["p1", "p2", "p3", "p4"],
                         "title": ["AI misuse of biology", "AI for attribution", "REFUSE me", "GARBLE"],
                         "abstract": ["a", None, "c", "d"]})


def test_codebook_and_prompt():
    cb = load_codebook(CODEBOOK)
    s = system_prompt(cb)
    assert "threat:" in s and "Worked examples" in s and "defence" in s


def test_codebook_needs_exact_categories(tmp_path):
    f = tmp_path / "cb.yaml"
    f.write_text("version: 1\nquestion: q\ncategories: {threat: x, defence: y}\n")
    with pytest.raises(ValueError, match="exactly"):
        load_codebook(f)


def test_candidates():
    pubs = pd.DataFrame({"pub_id": ["a", "b"], "year": [2020, 2019], "title": ["x", "y"], "is_aixbio": [True, False]})
    assert list(candidates(pubs).pub_id) == ["a"]


def test_code_records_resumable_and_never_guesses(tmp_path):
    cb, out, client = load_codebook(CODEBOOK), tmp_path / "auto.csv", FakeClient()
    res = code_records(_records().head(2), cb, out, client=client)
    assert dict(zip(res.pub_id, res.code)) == {"p1": "threat", "p2": "defence"}
    kw = client.calls[0]
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "(no abstract available)" in client.calls[1]["messages"][0]["content"]
    res = code_records(_records(), cb, out, client=client)       # resumes: only p3, p4 are new
    assert len(client.calls) == 4 and len(res) == 4
    assert dict(zip(res.pub_id, res.code))["p3"] == "refused"
    assert dict(zip(res.pub_id, res.code))["p4"] == "error"
    assert set(res.codebook_version) == {cb["version"]}


def _auto(n_threat=30, n_defence=15):
    rows = [{"pub_id": f"t{i}", "code": "threat", "confidence": 0.95} for i in range(n_threat)]
    rows += [{"pub_id": f"d{i}", "code": "defence", "confidence": 0.95} for i in range(n_defence)]
    rows += [{"pub_id": "low", "code": "threat", "confidence": 0.5}, {"pub_id": "b", "code": "both", "confidence": 0.9},
             {"pub_id": "r", "code": "refused", "confidence": None}]
    return pd.DataFrame(rows).assign(codebook_version="draft")


def test_review_sheet_hides_auto_code_from_coders():
    auto = _auto()
    recs = auto[["pub_id"]].assign(title="t")
    s = review_sheet(auto, recs)
    assert {"low", "b", "r"} <= set(s.pub_id)                      # always reviewed
    assert (s.review_reason == "random sample of threat").sum() == 10   # min_per_code beats 20% of 30
    assert (s.review_reason == "random sample of defence").sum() == 10
    cols = list(s.columns)
    assert cols.index("coder_a_code") < cols.index("auto_code") and "code" not in cols
    assert (s.coder_a_code == "").all() and s.double_code.dtype == bool


def test_merge_gate():
    auto = _auto()
    sheet = review_sheet(auto, auto[["pub_id"]].assign(title="t"))
    # Unfilled sheet: needs review.
    final, rep = merge_reviews(auto, [sheet])
    assert rep["status"] == "needs_review" and any("no human code" in p for p in rep["problems"])
    # Coders agree with the automated code, except the refusal (human says threat).
    filled = sheet.copy()
    filled["coder_a_code"] = filled.auto_code.replace({"refused": "threat"})
    filled.loc[filled.double_code, "coder_b_code"] = filled.loc[filled.double_code, "coder_a_code"]
    final, rep = merge_reviews(auto, [filled])
    assert rep["status"] == "passed", rep["problems"]
    assert rep["kappa_auto_vs_human"] == 1.0
    f = final.set_index("pub_id")
    assert f.loc["r", "code"] == "threat" and f.loc["r", "source"] == "human"
    assert f.loc["t29", "source"] in {"auto", "human"} and len(final) == len(auto)
    # A coder disagreement without adjudication blocks the gate ...
    i = filled.index[filled.double_code][0]
    filled.loc[i, "coder_b_code"] = "not_aixbio" if filled.loc[i, "coder_a_code"] != "not_aixbio" else "threat"
    _, rep = merge_reviews(auto, [filled])
    assert rep["status"] == "needs_review" and rep["disputed_pub_ids"] == [filled.loc[i, "pub_id"]]
    # ... until adjudicated.
    filled.loc[i, "adjudicated_code"] = filled.loc[i, "coder_a_code"]
    assert merge_reviews(auto, [filled])[1]["status"] == "passed"


def test_merge_rejects_bad_codes_and_accepts_manual_files():
    auto = _auto(3, 3)
    with pytest.raises(ValueError, match="review codes"):
        merge_reviews(auto, [pd.DataFrame({"pub_id": ["t0"], "code": ["pro-AI"]})])
    manual = pd.DataFrame({"pub_id": ["t0", "d0", "x9"], "code": ["threat", "defence", "threat"], "coder": "NB"})
    final, _ = merge_reviews(auto, [manual])
    assert final.set_index("pub_id").loc["x9", "code"] == "threat"    # hand-added paper kept


def test_kappa():
    assert cohen_kappa(["a", "b"], ["a", "b"]) == 1.0
    assert cohen_kappa([], []) is None
    assert cohen_kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0


def test_read_final_gate(tmp_path):
    final = pd.DataFrame({"pub_id": ["p1"], "code": ["threat"]})
    p = tmp_path / "final.csv"
    write_final(final, {"status": "needs_review", "problems": ["x"]}, p)
    with pytest.raises(ValueError, match="not passed review"):
        read_final(p)
    assert read_final(p, allow_unreviewed=True)[1]["status"] == "needs_review"
    final.to_csv(tmp_path / "nocp.csv", index=False)
    with pytest.raises(ValueError, match="missing"):
        read_final(tmp_path / "nocp.csv")


def test_panel_build_stance(tmp_path):
    from click.testing import CliRunner

    from greylit.cli import main
    from greylit.panel import apply_stance, build_pubs

    def rec(pid, year, title):
        return {"id": pid, "year": year, "title": title, "type": "article",
                "authors": [{"researcher_id": "a"}], "times_cited": 0}
    recs = [rec("p1", 2023, "x"), rec("p2", 2023, "y"), rec("p3", 2024, "z"), rec("p4", 2019, "w")]
    pubs, _ = build_pubs(recs)
    codes = pd.DataFrame({"pub_id": ["p1", "p2", "p3"], "code": ["threat", "defence", "both"]})
    s = apply_stance(pubs, codes).set_index("pub_id")
    assert list(s.is_aixbio_threat) == [True, False, True, False]
    assert list(s.is_aixbio_defence) == [False, True, True, False]

    hist = tmp_path / "h.jsonl"
    hist.write_text("\n".join(json.dumps(r) for r in recs))
    arms = tmp_path / "arms.csv"
    pd.DataFrame({"id": ["a"], "arm": ["treated"]}).to_csv(arms, index=False)
    fin = tmp_path / "final.csv"
    write_final(codes, {"status": "needs_review", "problems": ["unfinished"]}, fin)
    args = ["panel", "build", str(hist), "--arms", str(arms), "--stance", str(fin), "--out", str(tmp_path / "o")]
    r = CliRunner().invoke(main, args)
    assert r.exit_code != 0 and "not passed review" in str(r.exception)
    r = CliRunner().invoke(main, [*args, "--allow-unreviewed"])
    assert r.exit_code == 0, r.output
    pnl = pd.read_csv(tmp_path / "o" / "panel.csv")
    assert pnl.n_aixbio_threat.sum() == 2 and pnl.n_aixbio_defence.sum() == 2
    meta = json.loads((tmp_path / "o" / "panel_meta.json").read_text())
    assert meta["stance"]["status"] == "needs_review" and meta["stance"]["allow_unreviewed"] is True


def test_stance_cli_flow(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from greylit import stance as st
    from greylit.cli import main
    pubs = pd.DataFrame({"pub_id": ["p1", "p2"], "year": [2023, 2023], "title": ["AI misuse", "AI attribution"],
                         "is_aixbio": [True, True]})
    pubs.to_csv(tmp_path / "pubs.csv", index=False)
    run = CliRunner().invoke
    r = run(main, ["stance", "candidates", str(tmp_path / "pubs.csv"), "--out", str(tmp_path / "cand.csv")])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "cand.ids.txt").read_text().split() == ["p1", "p2"]
    (tmp_path / "abs.jsonl").write_text(json.dumps({"id": "p1", "abstract": "about misuse"}) + "\n")
    orig = st.code_records
    monkeypatch.setattr(st, "code_records", lambda *a, **k: orig(*a, **{**k, "client": FakeClient()}))
    r = run(main, ["stance", "code", str(tmp_path / "cand.csv"), "--abstracts", str(tmp_path / "abs.jsonl"),
                   "--codebook", CODEBOOK, "--out", str(tmp_path / "auto.csv")])
    assert r.exit_code == 0, r.output
    r = run(main, ["stance", "review-sheet", str(tmp_path / "auto.csv"), str(tmp_path / "cand.csv"),
                   "--out", str(tmp_path / "sheet.xlsx")])
    assert r.exit_code == 0, r.output
    sheet = pd.read_excel(tmp_path / "sheet.xlsx", dtype={"pub_id": str})
    sheet["coder_a_code"] = sheet.auto_code
    sheet.to_excel(tmp_path / "sheet.xlsx", index=False)
    r = run(main, ["stance", "merge", str(tmp_path / "auto.csv"), "--reviews", str(tmp_path / "sheet.xlsx"),
                   "--out", str(tmp_path / "final.csv")])
    assert r.exit_code == 0 and "status: passed" in r.output, r.output
