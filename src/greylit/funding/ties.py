"""Hand-coded funding ties: who was connected to which funder, how, and when.

A tie links one researcher to one funder for a span of years, through one
of three kinds of evidence (``tie_type``):

* ``stated``: a paper's acknowledgement or funding statement names the
  funder as supporting this researcher (or their work on that paper).
* ``institutional``: the researcher worked in, studied at, or held a role in
  a lab or organisation that the funder supported at the time (``via``
  names it), without the support being stated for them personally.
* ``network``: a personal or community tie to the funder's world (e.g.
  leading an effective-altruism group, a fellowship or programme run by
  the funder's grantees), with no funding of the researcher's own work.

Ties are dated: a tie counts for a year only if ``start_year <= year <=
end_year`` (a blank ``end_year`` means it was still active at the end of
the study window; a blank ``start_year`` means undatable, and the tie is
then left out of every year-based measure and listed in the check report).
Dating stops later careers leaking backwards onto earlier papers.

``confidence`` is ``high`` (blank means high) or ``low``. Use ``low`` for
a connection the evidence supports only in part, e.g. a later role is
documented but nothing shows a tie in the earlier years. The main
measures (``tie_stated``, ``tie_any``) use high-confidence ties only;
``tie_any_incl_low`` adds the low-confidence ones, for robustness.

Every row needs a second person to check it (``checked_by`` different from
``coder``, ``check`` = confirmed / rejected / revise). ``greylit ties check``
writes the checkpoint; ``greylit panel build --ties`` refuses a file whose
checkpoint has not passed unless ``--allow-unchecked`` (recorded in the
panel's meta). Rows are research data about named people: keep the file out
of the public repository.

``seed_from_records`` proposes rows from acknowledgement and funding text
(sentences naming a known funder) so coders confirm rather than type them.
A sentence assigned to authors by initials or surname gives a ``stated``
row. A sentence naming no individual (e.g. "gifts from X to MIT") gives
an ``institutional`` row with no researcher: coders assign it to study
researchers in the funded department, lab or centre that year (one row
each), or reject it.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path

import pandas as pd

from greylit.funding.grants import FUNDERS, funder_key, funders_in_text

TIE_TYPES = ("stated", "institutional", "network")
CHECKS = ("confirmed", "rejected", "revise")
SOURCE_TYPES = ("paper", "web", "cv", "linkedin", "interview", "grants_db", "other")
CONFIDENCE = ("high", "low")
COLUMNS = ["tie_id", "researcher_id", "name", "funder", "tie_type", "via", "role", "start_year", "end_year",
           "confidence", "evidence", "source_type", "source", "pub_id", "proposed_by", "coder", "checked_by", "check", "notes"]


# --- seeding stated ties from acknowledgements ---------------------------------

_SENT = re.compile(r"(?<=[a-z0-9\)\]])\.\s+(?=[A-Z])")


def _ascii(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _initials(author: Mapping) -> set[str]:
    first = re.findall(r"[^\W\d_]+", str(author.get("first_name") or ""))   # letters, accents included
    last = re.findall(r"[^\W\d_]+", str(author.get("last_name") or ""))
    if not first or not last:
        return set()
    f = "".join(w[0] for w in first).upper()  # "José" -> J
    out = {f + last[0][0].upper(), f[0] + last[0][0].upper()}
    if len(last) > 1:  # multi-part surnames: Hernández-Orallo -> JHO (and JH)
        out.add(f + "".join(w[0] for w in last).upper())
    return {_ascii(x) for x in out if len(x) >= 2}


_INITS = re.compile(r"\b(?:[A-Z]\.\s?){2,4}|\b[A-Z]{2,4}\b")


def _tokens(text: str) -> set[str]:
    return {t.replace(".", "").replace(" ", "").upper() for t in _INITS.findall(text)}


def _match(tokens: set[str], authors: list[Mapping], text: str = "") -> list[Mapping]:
    hit = []
    for a in authors:
        last = str(a.get("last_name") or "")
        if (_initials(a) & tokens) or (text and len(last) > 3 and re.search(rf"\b{re.escape(last)}\b", text)):
            hit.append(a)
    return hit


def _alias_spans(sentence: str, key: str) -> list[tuple[int, int]]:
    return [m.span() for a in FUNDERS[key][1] if len(a) >= 8
            for m in re.finditer(rf"\b{re.escape(a)}\b", sentence, re.IGNORECASE)]


def _snippet(sentence: str, key: str, width: int = 600) -> str:
    """The sentence, or for a long one the part around the funder's name."""
    sentence = " ".join(sentence.split())
    if len(sentence) <= width:
        return sentence
    spans = _alias_spans(sentence, key)
    s0 = max(0, spans[0][0] - width // 3) if spans else 0
    return ("... " if s0 else "") + sentence[s0:s0 + width] + " ..."


def _who(sentence: str, key: str, authors: list[Mapping]) -> tuple[list[Mapping], str]:
    """Authors a funding sentence ties to funder ``key``, and how:

    1. initials in the parenthesis right after the funder's name, as in
       "X (to A.B.), Open Philanthropy (C.D.), ..." (only C.D.);
    2. the clause's subject before the funder, as in "E.C.A. was supported
       by ... Open Philanthropy" (clauses split at semicolons);
    3. none found: the funder is named without a person."""
    for s0, e0 in _alias_spans(sentence, key):
        after = sentence[e0:e0 + 160]
        m = re.match(r"[^(;,.]{0,80}?\(([^)]*)\)", after)  # name continues ("Project", "Fund") then (...)
        if m:
            hit = _match(_tokens(m.group(1)), authors, m.group(1))
            if hit:
                return hit, "auto: initials after funder"
        clause_start = max(sentence.rfind(";", 0, s0) + 1, 0)
        before = sentence[clause_start:s0]
        verb = re.search(r"\b(?:(?:was|were|is|are|has been|have been)\b[^;]*?\b(?:support|fund)"
                         r"|(?:acknowledges?|thanks?|received?)\b[^;]*?\b(?:support|fund))", before)
        if verb:  # only the words before the verb: "E.C.A. and G.K. were supported by ..."
            subject = before[:verb.start()]
            hit = _match(_tokens(subject), authors, subject)
            if hit:
                return hit, "auto: subject of statement"
    return [], "auto: funder named, no author identified (assign or reject)"


def seed_from_records(records: Iterable[Mapping], researcher_ids: set[str] | None = None) -> pd.DataFrame:
    """Proposed ties from funding text. A sentence that names authors gives
    ``stated`` rows, one per researcher, funder and year (several papers in
    a year are listed together in ``pub_id`` / ``source``; ``evidence``
    quotes the first). A sentence naming a funder but no author (e.g.
    "gifts from X to MIT") gives one ``institutional`` row per paper with
    no researcher, its ``notes`` listing the study researchers on the
    paper, for coders to assign to members of the funded unit or reject.
    ``proposed_by`` says how the author was identified, so checkers can
    sort the less certain rows first."""
    rows = []
    for r in records:
        text = " ".join(str(r.get(k) or "") for k in ("funding_section", "acknowledgements"))
        if not funders_in_text(text):
            continue
        authors = [a for a in r.get("authors") or [] if a.get("researcher_id")]
        for sent in dict.fromkeys(_SENT.split(text)):  # dedupe repeated statements
            for k in funders_in_text(sent):
                named, how = _who(sent, k, authors)
                targets = [a for a in named if researcher_ids is None or a["researcher_id"] in researcher_ids]
                if named and not targets:
                    continue  # names only researchers outside the study
                study = [a for a in authors if researcher_ids is None or a["researcher_id"] in researcher_ids]
                if not named and not study:
                    continue  # no study researcher on the paper to assign it to
                hint = "study researchers on this paper: " + "; ".join(
                    f"{a.get('first_name', '')} {a.get('last_name', '')} ({a['researcher_id']})".strip()
                    for a in study)
                for a in targets or [{}]:
                    rows.append({
                        "researcher_id": a.get("researcher_id", ""),
                        "name": f"{a.get('first_name', '')} {a.get('last_name', '')}".strip(),
                        "funder": k, "tie_type": "stated" if a else "institutional",
                        "notes": "" if a else hint, "start_year": r.get("year"), "end_year": r.get("year"),
                        "evidence": _snippet(sent, k), "source_type": "paper",
                        "source": f"doi:{r['doi']}" if r.get("doi") else r.get("id"), "pub_id": r.get("id"),
                        "proposed_by": how, "title": r.get("title")})
    out = pd.DataFrame(rows, columns=[*COLUMNS, "title"])
    if not len(out):
        return _number(out)
    assigned = out[out.researcher_id != ""]
    first = assigned.sort_values("pub_id").groupby(["researcher_id", "funder", "start_year"], as_index=False)
    collapsed = first.agg(name=("name", "first"), tie_type=("tie_type", "first"), end_year=("end_year", "first"),
                          evidence=("evidence", "first"), source_type=("source_type", "first"),
                          source=("source", lambda s: "; ".join(dict.fromkeys(map(str, s)))),
                          pub_id=("pub_id", lambda s: "; ".join(dict.fromkeys(map(str, s)))),
                          proposed_by=("proposed_by", "max"), notes=("notes", "first"),
                          title=("title", "first"))
    loose = out[out.researcher_id == ""].drop_duplicates(["pub_id", "funder"])
    out = pd.concat([collapsed, loose], ignore_index=True)
    out = out.sort_values(["researcher_id", "funder", "start_year"], na_position="first")
    return _number(out[[*COLUMNS[1:], "title"]].fillna("")).reset_index(drop=True)


def _number(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.insert(0, "tie_id", "")
    df["tie_id"] = [f"T{i:04d}" for i in range(1, len(df) + 1)]
    return df


def template() -> pd.DataFrame:
    return pd.DataFrame(columns=COLUMNS)


# --- reading, validating and the checkpoint ------------------------------------

def _year(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", pd.NA), errors="coerce").astype("Int64")


def read_ties(path: str | Path) -> pd.DataFrame:
    """Load a ties file (CSV or .xlsx), normalising funders, check values
    and years. Raises on values outside the controlled vocabularies."""
    path = Path(path)
    df = (pd.read_excel(path, dtype=str) if path.suffix == ".xlsx" else pd.read_csv(path, dtype=str)).fillna("")
    missing = {"researcher_id", "funder", "tie_type", "start_year", "end_year", "coder", "checked_by",
               "check"} - set(df)
    if missing:
        raise ValueError(f"ties file needs columns {sorted(missing)}")
    for c in COLUMNS:
        if c not in df:
            df[c] = ""
    df = df[df[COLUMNS].apply(lambda r: any(str(v).strip() for v in r), axis=1)]  # blank lines
    for c in ("tie_type", "check", "source_type", "confidence"):
        df[c] = df[c].str.strip().str.lower()
    df["confidence"] = df.confidence.replace("", "high")
    errs = []
    bad = sorted(set(df.tie_type) - set(TIE_TYPES))
    if bad:
        errs.append(f"tie_type must be one of {TIE_TYPES}; found {bad}")
    bad = sorted(set(df.check) - set(CHECKS) - {""})
    if bad:
        errs.append(f"check must be one of {CHECKS} or blank; found {bad}")
    bad = sorted(set(df.confidence) - set(CONFIDENCE))
    if bad:
        errs.append(f"confidence must be one of {CONFIDENCE} or blank (= high); found {bad}")
    bad = sorted(set(df.source_type) - set(SOURCE_TYPES) - {""})
    if bad:
        errs.append(f"source_type must be one of {SOURCE_TYPES} or blank; found {bad}")
    df["start_year"], df["end_year"] = _year(df.start_year), _year(df.end_year)
    flipped = df[(df.start_year.notna()) & (df.end_year.notna()) & (df.start_year > df.end_year)]
    if len(flipped):
        errs.append(f"start_year after end_year in {sorted(flipped.tie_id)}")
    if errs:
        raise ValueError("; ".join(errs))
    df["funder_key"] = df.funder.map(lambda f: f if f in FUNDERS else (funder_key(f) or f.strip().lower()))
    if (df.tie_id == "").any():
        n = df.tie_id == ""
        df.loc[n, "tie_id"] = [f"N{i:04d}" for i in range(1, int(n.sum()) + 1)]
    return df.reset_index(drop=True)


def check_ties(ties: pd.DataFrame) -> dict:
    """The checkpoint report. Passed when every row has been checked by
    someone other than its coder and marked confirmed or rejected, every
    confirmed row names a researcher and a start year, and no tie_id is
    repeated."""
    t = ties
    who = t.coder.str.strip().str.lower()
    chk = t.checked_by.str.strip().str.lower()
    problems = []

    def rows(mask, what):
        if mask.any():
            ids = sorted(t.tie_id[mask])
            problems.append(f"{int(mask.sum())} rows {what}: {', '.join(ids[:15])}{' ...' if len(ids) > 15 else ''}")

    rows(t.check == "", "not checked")
    rows(t.check == "revise", "marked revise")
    rows((t.check != "") & (chk == ""), "with a check but no checked_by")
    rows((chk != "") & (chk == who), "checked by their own coder")
    rows((t.check != "rejected") & (who == ""), "with no coder")
    conf = t.check == "confirmed"
    rows(conf & (t.researcher_id.str.strip() == ""), "confirmed without a researcher_id")
    rows(conf & t.start_year.isna(), "confirmed without a start_year (undatable)")
    dup = t.tie_id.duplicated(keep=False)
    rows(dup, "with a repeated tie_id")
    unknown = sorted(set(t.funder_key[conf]) - set(FUNDERS))
    return {
        "status": "passed" if not problems else "needs_review",
        "problems": problems,
        "rows": len(t),
        "confirmed": int(conf.sum()), "rejected": int((t.check == "rejected").sum()),
        "by_type": t[conf].tie_type.value_counts().to_dict(),
        "low_confidence": int((conf & (t.confidence == "low")).sum()),
        "by_funder": t[conf].funder_key.value_counts().to_dict(),
        "researchers": int(t[conf].researcher_id.nunique()),
        "funders_not_in_registry": unknown,
    }


def write_checkpoint(ties_path: str | Path, report: dict) -> Path:
    p = Path(ties_path).with_suffix(".checkpoint.json")
    p.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return p


def load_checked(path: str | Path, *, allow_unchecked: bool = False) -> tuple[pd.DataFrame, dict]:
    """Ties for the panel: confirmed rows only, and only if the checkpoint
    (recomputed now, so edits since the last check are caught) has passed."""
    ties = read_ties(path)
    report = check_ties(ties)
    if report["status"] != "passed" and not allow_unchecked:
        raise ValueError(f"funding ties in {path} have not passed the check: " + "; ".join(report["problems"])
                         + ". Finish checking and rerun `greylit ties check`, or pass --allow-unchecked "
                         "for an exploratory build.")
    use = ties[(ties.check == "confirmed") | (allow_unchecked & (ties.check == ""))]
    use = use[(use.researcher_id.str.strip() != "") & use.start_year.notna()]
    return use, report


# --- panel measures -------------------------------------------------------------

def active_years(ties: pd.DataFrame, years: tuple[int, int]) -> pd.DataFrame:
    """One row per researcher, year, tie type and confidence in which a tie
    was active (blank end_year = active to the end of ``years``)."""
    y0, y1 = years
    conf = ties.confidence if "confidence" in ties else pd.Series("high", index=ties.index)
    rows = []
    for t, c in zip(ties.itertuples(), conf):
        end = y1 if pd.isna(t.end_year) else min(int(t.end_year), y1)
        for y in range(max(int(t.start_year), y0), end + 1):
            rows.append((t.researcher_id, y, t.tie_type, t.funder_key, c or "high"))
    return pd.DataFrame(rows, columns=["researcher_id", "year", "tie_type", "funder_key", "confidence"]
                        ).drop_duplicates()


def tie_panel(ties: pd.DataFrame, years: tuple[int, int]) -> pd.DataFrame:
    """Researcher-year flags: ``tie_stated`` (a high-confidence stated tie
    active that year), ``tie_any`` (a high-confidence tie of any type) and
    ``tie_any_incl_low`` (any tie, low confidence included)."""
    act = active_years(ties, years)
    cols = ["researcher_id", "year", "tie_stated", "tie_any", "tie_any_incl_low"]
    if not len(act):
        return pd.DataFrame(columns=cols)
    act = act.assign(_hi=act.confidence == "high", _st=(act.confidence == "high") & (act.tie_type == "stated"))
    g = act.groupby(["researcher_id", "year"])
    out = pd.DataFrame({"tie_stated": g._st.any(), "tie_any": g._hi.any(), "tie_any_incl_low": g.size() > 0})
    return out.reset_index()[cols]


def tie_covariates(ties: pd.DataFrame, years: tuple[int, int], pre: tuple[int, int]) -> pd.DataFrame:
    """Per researcher: a high-confidence tie of each type active in the
    pre-period, any such tie in the pre-period, any tie including low
    confidence, and the first year with a stated / any high-confidence tie."""
    act_all = active_years(ties, years)
    cols = ["researcher_id", *[f"tie_{t}_pre" for t in TIE_TYPES], "tie_any_pre", "tie_any_pre_incl_low",
            "first_tie_year_stated", "first_tie_year_any"]
    if not len(act_all):
        return pd.DataFrame(columns=cols)
    pre_all = act_all[(act_all.year >= pre[0]) & (act_all.year <= pre[1])]
    act = act_all[act_all.confidence == "high"]
    in_pre = act[(act.year >= pre[0]) & (act.year <= pre[1])]
    out = pd.DataFrame(index=pd.Index(sorted(act_all.researcher_id.unique()), name="researcher_id"))
    for t in TIE_TYPES:
        out[f"tie_{t}_pre"] = out.index.isin(in_pre.researcher_id[in_pre.tie_type == t])
    out["tie_any_pre"] = out.index.isin(in_pre.researcher_id)
    out["tie_any_pre_incl_low"] = out.index.isin(pre_all.researcher_id)
    out["first_tie_year_stated"] = act[act.tie_type == "stated"].groupby("researcher_id").year.min()
    out["first_tie_year_any"] = act.groupby("researcher_id").year.min()
    for c in ("first_tie_year_stated", "first_tie_year_any"):
        out[c] = out[c].astype("Int64")
    return out.reset_index()[cols]


def pubs_with_ties(pubs: pd.DataFrame, authorships: pd.DataFrame, ties: pd.DataFrame,
                   years: tuple[int, int]) -> pd.DataFrame:
    """Paper flags: ``tied_stated`` / ``tied_any`` / ``tied_any_incl_low``
    when at least one author had an active tie of that kind in the paper's
    year."""
    tp = tie_panel(ties, years)
    a = authorships[["pub_id", "researcher_id"]].merge(pubs[["pub_id", "year"]], on="pub_id")
    a = a.merge(tp, on=["researcher_id", "year"], how="left")
    src = ["tie_stated", "tie_any", "tie_any_incl_low"]
    new = {c: c.replace("tie_", "tied_", 1) for c in src}
    g = a.groupby("pub_id")[src].agg(lambda s: s.fillna(False).astype(bool).any())
    out = pubs.drop(columns=[c for c in new.values() if c in pubs]).merge(
        g.rename(columns=new), left_on="pub_id", right_index=True, how="left")
    for c in new.values():
        out[c] = out[c].fillna(False).astype(bool)
    return out
