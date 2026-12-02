"""Export a built corpus as network tables for R / igraph (``r/greylit``).

Writes, keyed on stable IDs (never name strings):

- ``works``: one row per document (``key`` = ``doc_id``; title, year, date,
  doc_type, venue, DOI, a short label, one ``flag_<name>`` column per flag);
- ``citation_edges``: ``source_key`` (citing ``doc_id``) -> ``target_key``
  (the cited document's ``doc_id`` when it is in the corpus, else its
  namespaced reference ID, e.g. ``dimensions:pub.123``), with the citing
  year and ``target_in_corpus``;
- ``authorships``: ``doc_id``, ``position``, ``person_id``, ``year`` (from
  ``greylit corpus authors``);
- ``persons``: ``person_id``, ``display_name``, ``id_basis``, and, when a
  funding run is given, ``in_roster`` / ``funded_since`` /
  ``funded_since_observed`` / ``funders`` from its ``funded_roster.csv``;
- ``versions``: preprint -> published pairs (``r/greylit``'s
  ``collapse_versions()`` merges them into one work when wanted).

Column names follow the R package's conventions (``key``, ``source_key``,
``target_key``), so its builders take these tables directly.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .io import read_corpus
from .versions import version_links


def _short_label(d) -> str:
    first = d.authors[0] if d.authors else None
    if first:
        sur = first.split(",")[0].strip() if "," in first else first.split()[-1]
        return f"{sur} {d.year}" if d.year else sur
    return (d.title[:40] + ("..." if len(d.title) > 40 else "")) if d.title else (d.doc_id or "")


def export_network(corpus_dir: str | Path, out_dir: str | Path, *, funding_dir: str | Path | None = None,
                   parquet: bool | None = None) -> dict[str, Path]:
    corpus_dir, out = Path(corpus_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    corpus = read_corpus(corpus_dir)
    docs = corpus.documents

    flag_names = sorted({k for d in docs for k in d.flags})
    works = pd.DataFrame([{
        "key": d.doc_id, "title": d.title, "year": d.year, "date": d.date, "doc_type": d.doc_type.value,
        "venue": d.venue, "doi": d.doi, "dimensions_id": d.dimensions_id, "label": _short_label(d),
        "n_authors": len(d.authors), "n_references": len(d.references),
        **{f"flag_{f}": bool(d.flags.get(f, False)) for f in flag_names},
    } for d in docs])

    # Resolve references to corpus documents where possible.
    by_ref: dict[str, str] = {}
    for d in docs:
        if d.dimensions_id:
            by_ref[f"dimensions:{d.dimensions_id}"] = d.doc_id
        if d.doi:
            by_ref[f"doi:{d.doi}"] = d.doc_id
    edges = []
    for d in docs:
        for ref in dict.fromkeys(d.references):
            tgt = by_ref.get(ref, ref)
            if tgt != d.doc_id:
                edges.append({"source_key": d.doc_id, "target_key": tgt, "year": d.year,
                              "target_in_corpus": ref in by_ref})
    citation_edges = pd.DataFrame(edges, columns=["source_key", "target_key", "year", "target_in_corpus"])

    tables = {"works": works, "citation_edges": citation_edges,
              "versions": version_links(docs)}

    auth_path = corpus_dir / "authorships.csv"
    if auth_path.exists():
        a = pd.read_csv(auth_path, dtype=str)
        years = {d.doc_id: d.year for d in docs}
        tables["authorships"] = pd.DataFrame({
            "doc_id": a.doc_id, "position": pd.to_numeric(a.position), "person_id": a.person_id,
            "year": a.doc_id.map(years)})
        persons = pd.read_csv(corpus_dir / "persons.csv", dtype=str)
        keep = [c for c in ["person_id", "display_name", "id_basis", "orcid", "openalex", "dimensions",
                            "n_docs", "id_conflict", "ambiguous_link"] if c in persons.columns]
        persons = persons[keep]
        if funding_dir is not None:
            roster = pd.read_csv(Path(funding_dir) / "funded_roster.csv", dtype=str)
            roster = roster.rename(columns={"person_key": "person_id"})[
                ["person_id", "in_roster", "funded_since", "funded_since_observed", "funders"]]
            persons = persons.merge(roster, on="person_id", how="left")
            persons["in_roster"] = persons["in_roster"].fillna("False").map(lambda v: str(v) == "True")
        tables["persons"] = persons

    if parquet is None:
        try:
            import pyarrow  # noqa: F401
            parquet = True
        except ImportError:
            parquet = False
    written = {}
    for name, df in tables.items():
        written[f"{name}_csv"] = out / f"{name}.csv"
        df.to_csv(written[f"{name}_csv"], index=False)
        if parquet:
            written[f"{name}_parquet"] = out / f"{name}.parquet"
            df.to_parquet(written[f"{name}_parquet"], index=False)
    return written
