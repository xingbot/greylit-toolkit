"""Stance coding of AI-biosecurity papers, with human review checkpoints.

The panel's ``is_aixbio`` flag (an AI term plus a biosecurity phrase in
the title) finds AI-and-biosecurity papers of *any* stance. The study's
outcome is narrower: papers framing AI as a source of biological risk
(``threat``), as distinct from AI used to strengthen biosecurity
(``defence``). This module codes stance in four steps, each ending in a
file a person checks before the next step uses it:

1. ``candidates``  - the flagged papers (any arm, any year) to code.
2. ``code``        - automated coding of title + abstract against a
                     codebook (YAML) by a language model; one row per
                     paper with code, confidence and a short rationale.
                     Resumable; papers already coded are skipped.
3. ``review_sheet``- **checkpoint 1**: a sheet for the team. Every
                     low-confidence, ``both``, refused or failed code,
                     plus a stratified random sample of the rest; a
                     share of rows is marked for a second, independent
                     coder (agreement between people).
4. ``merge``       - **checkpoint 2**: human codes override automated
                     ones; agreement (Cohen's kappa) between the
                     automated and human codes, and between coders, is
                     reported; disagreements between coders must be
                     adjudicated. The result carries a ``status``:
                     ``passed`` only when every review row is coded,
                     every dispute adjudicated, and automated-vs-human
                     kappa reaches the threshold.

``greylit panel build --stance`` refuses a code file whose status is not
``passed`` (unless ``--allow-unreviewed``, recorded in panel_meta.json),
so unchecked codes cannot reach the analysis silently.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

import numpy as np
import pandas as pd

CODES = ("threat", "defence", "both", "not_aixbio")
UNCODED = ("refused", "error")
DEFAULT_MODEL = "claude-opus-5-5"
HUMAN_COLS = ["coder_a", "coder_a_code", "coder_b", "coder_b_code", "adjudicated_code", "notes"]


# --- 1. candidates -----------------------------------------------------------

def candidates(pubs: pd.DataFrame, *, flag: str = "is_aixbio") -> pd.DataFrame:
    """Papers to code: rows of the panel's ``pubs`` table with ``flag``."""
    if flag not in pubs:
        raise ValueError(f"pubs has no {flag!r} column; rebuild the panel with this version of greylit")
    cols = [c for c in ("pub_id", "work_id", "doi", "year", "type", "journal_title", "title") if c in pubs]
    return pubs.loc[pubs[flag].astype(bool), cols].sort_values(["year", "pub_id"]).reset_index(drop=True)


# --- 2. automated coding -------------------------------------------------------

def load_codebook(path: str | Path) -> dict:
    import yaml

    cb = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    missing = {"version", "question", "categories"} - set(cb)
    if missing:
        raise ValueError(f"codebook needs {sorted(missing)}")
    if set(cb["categories"]) != set(CODES):
        raise ValueError(f"codebook categories must be exactly {CODES}")
    return cb


def system_prompt(codebook: Mapping) -> str:
    """The fixed instructions sent with every paper (cached across calls)."""
    lines = [codebook["question"].strip(), "", "Categories:"]
    for name, definition in codebook["categories"].items():
        lines.append(f"- {name}: {' '.join(str(definition).split())}")
    if codebook.get("rules"):
        lines += ["", "Decision rules:"] + [f"- {' '.join(str(r).split())}" for r in codebook["rules"]]
    if codebook.get("examples"):
        lines += ["", "Worked examples:"]
        for ex in codebook["examples"]:
            lines.append(f'- "{ex["title"]}" -> {ex["code"]}: {" ".join(str(ex.get("why", "")).split())}')
    lines += ["", ("Judge only from the title and abstract given. Confidence is your probability (0-1) that a "
                   "careful human coder applying this codebook would choose the same category. Keep the "
                   "rationale to one or two sentences naming the words that decided it.")]
    return "\n".join(lines)


_SCHEMA = {
    "type": "object",
    "properties": {
        "code": {"type": "string", "enum": list(CODES)},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
    "required": ["code", "confidence", "rationale"],
    "additionalProperties": False,
}


def code_one(client, system: str, record: Mapping, *, model: str = DEFAULT_MODEL, effort: str = "medium") -> dict:
    """Code one paper. Refusals and malformed replies come back as codes
    ``refused`` / ``error`` (never guessed), so review picks them up."""
    def _txt(v):
        return "" if v is None or pd.isna(v) else str(v).strip()

    text = f"Title: {_txt(record.get('title'))}\n\nAbstract: {_txt(record.get('abstract')) or '(no abstract available)'}"
    resp = client.beta.messages.create(
        model=model,
        max_tokens=2048,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # a safety decline on a biosecurity abstract is retried on a fallback model
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{"role": "user", "content": text}],
    )
    base = {"model": getattr(resp, "model", model), "stop_reason": resp.stop_reason}
    if resp.stop_reason == "refusal":
        return {**base, "code": "refused", "confidence": None, "rationale": None}
    try:
        out = json.loads(next(b.text for b in resp.content if b.type == "text"))
        return {**base, "code": out["code"], "confidence": float(out["confidence"]),
                "rationale": out["rationale"]}
    except (StopIteration, ValueError, KeyError, TypeError) as e:
        return {**base, "code": "error", "confidence": None, "rationale": f"unparsed reply: {e}"}


def code_records(records: pd.DataFrame, codebook: Mapping, out_path: str | Path, *, client=None,
                 model: str = DEFAULT_MODEL, effort: str = "medium", progress=None) -> pd.DataFrame:
    """Code every record not already in ``out_path`` (resumable), appending
    one row per paper as it goes. ``records`` needs ``pub_id`` and
    ``title``; ``abstract`` is used when present."""
    out_path = Path(out_path)
    done = pd.read_csv(out_path, dtype={"pub_id": str}) if out_path.exists() else pd.DataFrame()
    seen = set(done.pub_id) if len(done) else set()
    todo = records[~records.pub_id.astype(str).isin(seen)]
    if client is None:
        import anthropic

        client = anthropic.Anthropic()
    system = system_prompt(codebook)
    cols = ["pub_id", "code", "confidence", "rationale", "model", "stop_reason", "codebook_version"]
    for i, rec in enumerate(todo.to_dict("records"), 1):
        try:
            row = code_one(client, system, rec, model=model, effort=effort)
        except Exception as e:  # noqa: BLE001 - record and move on; review sees it
            row = {"code": "error", "confidence": None, "rationale": f"{type(e).__name__}: {e}",
                   "model": model, "stop_reason": None}
        row = {"pub_id": str(rec["pub_id"]), **row, "codebook_version": codebook["version"]}
        pd.DataFrame([row], columns=cols).to_csv(out_path, mode="a", header=not out_path.exists(), index=False)
        if progress:
            progress(i, len(todo), row)
    return pd.read_csv(out_path, dtype={"pub_id": str})


# --- 3. checkpoint 1: review sheet ---------------------------------------------

def review_sheet(auto: pd.DataFrame, records: pd.DataFrame, *, sample_frac: float = 0.2, min_per_code: int = 10,
                 low_confidence: float = 0.7, double_frac: float = 0.3, seed: int = 2021) -> pd.DataFrame:
    """Rows for human coding. Always included: codes below
    ``low_confidence``, ``both``, ``refused`` and ``error``. Plus a random
    ``sample_frac`` of each remaining code (at least ``min_per_code``, or all
    of a smaller code). ``double_frac`` of rows are marked for a second
    coder. The automated code is left out of the coder columns so coders
    are not anchored; it is kept in ``auto_code`` for after."""
    rng = np.random.default_rng(seed)
    a = auto.copy()
    a["pub_id"] = a.pub_id.astype(str)
    conf = pd.to_numeric(a.confidence, errors="coerce")
    must = a.code.isin(["both", *UNCODED]) | (conf < low_confidence) | conf.isna()
    reason = pd.Series("", index=a.index)
    reason[conf < low_confidence] = "low confidence"
    reason[a.code == "both"] = "coded both"
    reason[a.code.isin(UNCODED)] = "not coded (" + a.code + ")"
    picked = [a[must].assign(review_reason=reason[must])]
    for code, g in a[~must].groupby("code"):
        n = min(len(g), max(min_per_code, round(sample_frac * len(g))))
        idx = rng.choice(g.index.to_numpy(), size=n, replace=False)
        picked.append(a.loc[idx].assign(review_reason=f"random sample of {code}"))
    s = pd.concat(picked).drop_duplicates("pub_id")
    s["double_code"] = rng.random(len(s)) < double_frac
    rec = records.assign(pub_id=records.pub_id.astype(str))
    keep = [c for c in ("pub_id", "year", "doi", "journal_title", "title", "abstract") if c in rec]
    s = s.merge(rec[keep], on="pub_id", how="left")
    s = s.rename(columns={"code": "auto_code", "confidence": "auto_confidence", "rationale": "auto_rationale"})
    for c in HUMAN_COLS:
        s[c] = ""
    front = ["pub_id", "year", "doi", "journal_title", "title", "abstract", "review_reason", "double_code",
             *HUMAN_COLS, "auto_code", "auto_confidence", "auto_rationale"]
    return s[[c for c in front if c in s]].sort_values(["review_reason", "pub_id"]).reset_index(drop=True)


# --- 4. checkpoint 2: merge and gate -------------------------------------------

def cohen_kappa(a: Iterable, b: Iterable) -> float | None:
    x, y = pd.Series(list(a), dtype=str), pd.Series(list(b), dtype=str)
    if len(x) == 0:
        return None
    po = float((x.values == y.values).mean())
    cats = sorted(set(x) | set(y))
    pe = sum(float((x == c).mean()) * float((y == c).mean()) for c in cats)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def _clean(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.strip().str.lower()


def merge_reviews(auto: pd.DataFrame, reviews: Iterable[pd.DataFrame], *, min_kappa: float = 0.7
                  ) -> tuple[pd.DataFrame, dict]:
    """Final codes and the checkpoint report.

    ``reviews`` are filled review sheets and/or manual code files (columns
    ``pub_id`` plus ``coder_a_code`` or ``code``). Human code per paper:
    the adjudicated code if given, else the coders' shared code; coders who
    disagree without adjudication make the paper ``disputed``. Papers with
    a human code use it (``source`` = human); the rest keep the automated
    code (``source`` = auto)."""
    a = auto.assign(pub_id=auto.pub_id.astype(str)).drop_duplicates("pub_id", keep="last")
    frames = []
    for r in reviews:
        r = r.copy()
        r["pub_id"] = r.pub_id.astype(str)
        if "code" in r and "coder_a_code" not in r:  # simple manual file
            r = r.rename(columns={"code": "coder_a_code", "coder": "coder_a"})
        for c in HUMAN_COLS:
            r[c] = r.get(c, "")
        frames.append(r[["pub_id", *HUMAN_COLS]])
    rv = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["pub_id", *HUMAN_COLS])
    rv = rv.drop_duplicates("pub_id", keep="last")
    ca, cb, adj = _clean(rv.coder_a_code), _clean(rv.coder_b_code), _clean(rv.adjudicated_code)
    bad = sorted((set(ca) | set(cb) | set(adj)) - set(CODES) - {""})
    if bad:
        raise ValueError(f"review codes must be one of {CODES}; found {bad}")
    human = np.where(adj != "", adj, np.where((cb == "") | (ca == cb), ca, "disputed"))
    rv = rv.assign(human_code=human)
    uncoded = rv[rv.human_code == ""]
    disputed = rv[rv.human_code == "disputed"]
    done = rv[~rv.human_code.isin(["", "disputed"])]

    final = a[["pub_id", "code", "confidence", "codebook_version"]].rename(columns={"code": "auto_code"})
    final = final.merge(done[["pub_id", "human_code"]], on="pub_id", how="outer")
    final["code"] = final.human_code.where(final.human_code.notna(), final.auto_code)
    final["source"] = np.where(final.human_code.notna(), "human", "auto")

    both = done.merge(a[["pub_id", "code"]], on="pub_id")
    both = both[~both.code.isin(UNCODED)]
    k_auto = cohen_kappa(both.code, both.human_code)
    two = rv[(ca != "") & (cb != "")]
    k_human = cohen_kappa(_clean(two.coder_a_code), _clean(two.coder_b_code)) if len(two) else None
    unreviewed_uncoded = final[(final.source == "auto") & final.code.isin(UNCODED)]
    problems = []
    if len(uncoded):
        problems.append(f"{len(uncoded)} review rows have no human code")
    if len(disputed):
        problems.append(f"{len(disputed)} coder disagreements need an adjudicated_code")
    if k_auto is None:
        problems.append("no reviewed papers to measure agreement")
    elif k_auto < min_kappa:
        problems.append(f"automated-vs-human kappa {k_auto:.2f} is below {min_kappa}")
    if len(unreviewed_uncoded):
        problems.append(f"{len(unreviewed_uncoded)} papers were refused or failed and have no human code")
    report = {
        "status": "passed" if not problems else "needs_review",
        "problems": problems,
        "papers": len(final), "human_coded": int((final.source == "human").sum()),
        "kappa_auto_vs_human": None if k_auto is None else round(k_auto, 3),
        "n_auto_vs_human": len(both),
        "kappa_between_coders": None if k_human is None else round(k_human, 3),
        "n_double_coded": len(two),
        "agreement_auto_vs_human": round(float((both.code == both.human_code).mean()), 3) if len(both) else None,
        "confusion_auto_vs_human": (pd.crosstab(both.code, both.human_code).to_dict() if len(both) else {}),
        "min_kappa": min_kappa,
        "codebook_versions": sorted(map(str, a.codebook_version.dropna().unique())) if "codebook_version" in a else [],
        "codes": final.code.value_counts().to_dict(),
        "disputed_pub_ids": sorted(disputed.pub_id),
    }
    return final[["pub_id", "code", "source", "auto_code", "human_code", "confidence", "codebook_version"]], report


def write_final(final: pd.DataFrame, report: dict, path: str | Path) -> None:
    path = Path(path)
    final.to_csv(path, index=False)
    path.with_suffix(".checkpoint.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")


def read_final(path: str | Path, *, allow_unreviewed: bool = False) -> tuple[pd.DataFrame, dict]:
    """Load final codes for the panel, enforcing the review checkpoint."""
    path = Path(path)
    cp = path.with_suffix(".checkpoint.json")
    report = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {"status": "missing",
                                                                              "problems": ["no checkpoint file"]}
    if report.get("status") != "passed" and not allow_unreviewed:
        raise ValueError(f"stance codes in {path} have not passed review ({report.get('status')}): "
                         + "; ".join(report.get("problems", [])) + ". Finish the review and rerun "
                         "`greylit stance merge`, or pass --allow-unreviewed for an exploratory build.")
    return pd.read_csv(path, dtype={"pub_id": str}), report
