"""Standing completeness / reconciliation checks over a built corpus.

Choose the reference set to match the sources' scopes. Against "all
documents", a source with a narrower remit (a focused bibliography next to
a broad Dimensions pull) shows low coverage that is scope, not missing
data. Checking each source against the tracker, or a flagged subset, asks
the question that matters: are the documents we say are in the study
present in every source that should have them?

Answers, from the documents and provenance tables alone:

- **Coverage**: for each source, by year and document type, what share of
  the reference set it contains. The reference set is the whole corpus by
  default, or the documents of one source (e.g. the tracker) and/or with
  one flag (e.g. ``bsai_focus``).
- **Gaps**: which reference documents each source is missing.
- **Year anomalies**: years where a source's coverage drops far below its
  own usual level, or to zero inside its active range (a missing export
  batch); and years where the corpus as a whole dips relative to the
  neighbouring years (a year missing from every source).
- **Match review**: fuzzy and near-year title matches, which deserve a
  human look before analysis.

Everything here reads the corpus; nothing modifies it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .merge import Corpus

UNKNOWN_YEAR = -1  # stands in for a missing year in group-bys


@dataclass
class ReconcileReport:
    reference: str
    coverage: pd.DataFrame
    gaps: pd.DataFrame
    year_anomalies: pd.DataFrame
    match_review: pd.DataFrame
    summary: list[str] = field(default_factory=list)


def _doc_frame(corpus: Corpus) -> pd.DataFrame:
    rows = []
    for d in corpus.documents:
        rows.append({
            "doc_id": d.doc_id, "title": d.title,
            "year": d.year if d.year is not None else UNKNOWN_YEAR,
            "doc_type": d.doc_type.value, "sources": list(d.sources),
            "flags": dict(d.flags),
        })
    return pd.DataFrame(rows, columns=["doc_id", "title", "year", "doc_type", "sources", "flags"])


def reference_set(corpus: Corpus, reference: str | None = None, flag: str | None = None) -> pd.DataFrame:
    """Documents to check coverage against: all documents, or those in
    source ``reference``, and/or with ``flag`` true."""
    df = _doc_frame(corpus)
    if reference:
        df = df[df["sources"].map(lambda s: reference in s)]
    if flag:
        df = df[df["flags"].map(lambda f: bool(f.get(flag, False)))]
    return df.reset_index(drop=True)


def coverage_table(corpus: Corpus, reference: str | None = None, flag: str | None = None,
                   sources: list[str] | None = None) -> pd.DataFrame:
    """Long table: ``source, year, doc_type, n_reference, n_present, share``
    (``year = -1`` for documents with no year), plus ``doc_type = "all"``
    rows totalled across types."""
    ref = reference_set(corpus, reference, flag)
    if sources is None:
        sources = sorted({s for d in corpus.documents for s in d.sources})
    sources = [s for s in sources if s != reference]
    rows = []
    for by_type in (True, False):
        keys = ["year", "doc_type"] if by_type else ["year"]
        for key, grp in ref.groupby(keys, dropna=False):
            year, dtype = (key if by_type else (key[0] if isinstance(key, tuple) else key, "all"))
            n = len(grp)
            for s in sources:
                present = int(grp["sources"].map(lambda xs, s=s: s in xs).sum())
                rows.append({"source": s, "year": int(year), "doc_type": dtype,
                             "n_reference": n, "n_present": present, "share": present / n if n else float("nan")})
    out = pd.DataFrame(rows, columns=["source", "year", "doc_type", "n_reference", "n_present", "share"])
    return out.sort_values(["source", "doc_type", "year"]).reset_index(drop=True)


def gap_table(corpus: Corpus, reference: str | None = None, flag: str | None = None,
              sources: list[str] | None = None, doc_types: dict[str, list[str]] | None = None) -> pd.DataFrame:
    """One row per (reference document, source missing it).

    ``doc_types`` optionally limits which document types each source is
    *expected* to hold, e.g. ``{"pubmed": ["journal"], "scopus": ["journal",
    "conference", "book"]}``: a grey-literature report absent from PubMed is
    not a gap. Sources not listed are expected to hold everything."""
    ref = reference_set(corpus, reference, flag)
    if sources is None:
        sources = sorted({s for d in corpus.documents for s in d.sources})
    sources = [s for s in sources if s != reference]
    rows = []
    for _, d in ref.iterrows():
        for s in sources:
            if s in d["sources"]:
                continue
            expected = (doc_types or {}).get(s)
            if expected is not None and d["doc_type"] not in expected:
                continue
            rows.append({"doc_id": d["doc_id"], "missing_from": s, "title": d["title"],
                         "year": None if d["year"] == UNKNOWN_YEAR else d["year"],
                         "doc_type": d["doc_type"], "in_sources": "; ".join(d["sources"])})
    return pd.DataFrame(rows, columns=["doc_id", "missing_from", "title", "year", "doc_type", "in_sources"])


def year_anomalies(coverage: pd.DataFrame, corpus: Corpus | None = None, *, drop_ratio: float = 0.5,
                   min_expected: int = 5, window: int = 2) -> pd.DataFrame:
    """Flag years that look like missing data.

    - ``missing_year``: a source holds none of the reference documents for a
      year inside its active range (between its first and last year with
      any), while at least ``min_expected`` reference documents exist.
    - ``coverage_drop``: a source's share for a year is below ``drop_ratio``
      times its median share over its active years, with at least
      ``min_expected`` reference documents that year.
    - ``corpus_dip`` (needs ``corpus``): the corpus's document count for a
      year is below ``drop_ratio`` times the median of the ``window`` years
      on either side (the first and last years are never flagged: a field's
      early years and the current, partly indexed year are naturally
      sparse). A real decline can trigger this too; it is a prompt to
      check, not a verdict.

    Uses the ``doc_type = "all"`` rows unless only per-type rows exist.
    """
    rows = []
    cov = coverage[(coverage["doc_type"] == "all") & (coverage["year"] != UNKNOWN_YEAR)]
    for source, g in cov.groupby("source"):
        g = g.sort_values("year")
        active = g[g["n_present"] > 0]
        if active.empty:
            rows.append({"kind": "source_empty", "source": source, "year": None,
                         "n_reference": int(g["n_reference"].sum()), "n_present": 0,
                         "share": 0.0, "baseline": None,
                         "detail": "source holds none of the reference documents"})
            continue
        lo, hi = active["year"].min(), active["year"].max()
        inside = g[(g["year"] >= lo) & (g["year"] <= hi)]
        baseline = float(active["share"].median())
        for _, r in inside.iterrows():
            if r["n_reference"] < min_expected:
                continue
            if r["n_present"] == 0:
                kind = "missing_year"
            elif r["share"] < drop_ratio * baseline:
                kind = "coverage_drop"
            else:
                continue
            rows.append({"kind": kind, "source": source, "year": int(r["year"]),
                         "n_reference": int(r["n_reference"]), "n_present": int(r["n_present"]),
                         "share": float(r["share"]), "baseline": baseline,
                         "detail": f"{source}, {int(r['year'])}: holds {int(r['n_present'])}/"
                                   f"{int(r['n_reference'])} ({r['share']:.0%}) vs its usual {baseline:.0%}"})

    if corpus is not None:
        years = pd.Series([d.year for d in corpus.documents if d.year is not None])
        if not years.empty:
            counts = years.value_counts().reindex(range(years.min(), years.max() + 1), fill_value=0)
            for y, n in counts.items():
                before = [counts[k] for k in range(y - window, y) if k in counts.index]
                after = [counts[k] for k in range(y + 1, y + window + 1) if k in counts.index]
                # Needs years on both sides: a field's first (or latest,
                # partially indexed) year is naturally sparse, not missing.
                if not before or not after:
                    continue
                neigh = before + after
                med = float(pd.Series(neigh).median())
                if med >= min_expected and n < drop_ratio * med:
                    rows.append({"kind": "corpus_dip", "source": None, "year": int(y),
                                 "n_reference": None, "n_present": int(n), "share": None, "baseline": med,
                                 "detail": f"corpus has {int(n)} documents in {y} vs median {med:.0f} "
                                           f"in the {window} years either side"})
    return pd.DataFrame(rows, columns=["kind", "source", "year", "n_reference", "n_present",
                                       "share", "baseline", "detail"])


def match_review(corpus: Corpus) -> pd.DataFrame:
    """Provenance rows matched by fuzzy or near-year title, next to the
    document's merged title and year, for a human check."""
    docs = {d.doc_id: d for d in corpus.documents}
    rows = []
    for p in corpus.provenance:
        if p.match_method not in {"fuzzy_title", "title_near_year"}:
            continue
        d = docs.get(p.doc_id)
        rows.append({"doc_id": p.doc_id, "source": p.source, "source_batch": p.source_batch,
                     "match_method": p.match_method, "score": p.match_score,
                     "source_title": p.title, "document_title": d.title if d else None,
                     "document_year": d.year if d else None,
                     "source_record_id": p.source_record_id})
    return pd.DataFrame(rows, columns=["doc_id", "source", "source_batch", "match_method", "score",
                                       "source_title", "document_title", "document_year", "source_record_id"])


def reconcile(corpus: Corpus, *, reference: str | None = None, flag: str | None = None,
              sources: list[str] | None = None, doc_types: dict[str, list[str]] | None = None,
              drop_ratio: float = 0.5, min_expected: int = 5) -> ReconcileReport:
    """Run every check and collect the results with a plain-text summary."""
    cov = coverage_table(corpus, reference, flag, sources)
    gaps = gap_table(corpus, reference, flag, sources, doc_types)
    anomalies = year_anomalies(cov, corpus, drop_ratio=drop_ratio, min_expected=min_expected)
    review = match_review(corpus)

    ref_label = " & ".join(x for x in [f"source={reference}" if reference else None,
                                       f"flag={flag}" if flag else None] if x) or "all documents"
    n_ref = len(reference_set(corpus, reference, flag))
    summary = [f"Reference set: {ref_label} ({n_ref} documents)."]
    tot = cov[(cov["doc_type"] == "all")].groupby("source")[["n_present", "n_reference"]].sum()
    for s, r in tot.iterrows():
        n_gap = int((gaps["missing_from"] == s).sum())
        summary.append(f"{s}: holds {int(r['n_present'])}/{int(r['n_reference'])} "
                       f"({r['n_present'] / r['n_reference']:.0%}); {n_gap} expected documents missing.")
    for _, a in anomalies.iterrows():
        summary.append(f"[{a['kind']}] {a['detail']}")
    if len(review):
        summary.append(f"{len(review)} fuzzy / near-year title matches to review.")
    return ReconcileReport(reference=ref_label, coverage=cov, gaps=gaps,
                           year_anomalies=anomalies, match_review=review, summary=summary)


def write_report(report: ReconcileReport, out_dir: str | Path) -> dict[str, Path]:
    """Write each table as CSV plus ``summary.md``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = {}
    for name in ["coverage", "gaps", "year_anomalies", "match_review"]:
        written[name] = out / f"{name}.csv"
        getattr(report, name).to_csv(written[name], index=False)

    cov = report.coverage[(report.coverage["doc_type"] == "all") & (report.coverage["year"] != UNKNOWN_YEAR)]
    lines = ["# Corpus reconciliation", "", *[f"- {s}" for s in report.summary], ""]
    if not cov.empty:
        wide = cov.pivot_table(index="year", columns="source", values="n_present", aggfunc="sum").fillna(0).astype(int)
        ref_n = cov.groupby("year")["n_reference"].first()
        wide.insert(0, "reference", ref_n)
        lines += ["## Documents present by year", "", _markdown_table(wide.reset_index()), ""]
    written["summary"] = out / "summary.md"
    written["summary"].write_text("\n".join(lines), encoding="utf-8")
    return written


def _markdown_table(df: pd.DataFrame) -> str:
    cols = [str(c) for c in df.columns]
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        out.append("| " + " | ".join(str(v) for v in r.tolist()) + " |")
    return "\n".join(out)
