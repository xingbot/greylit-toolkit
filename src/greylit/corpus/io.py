"""Read and write a corpus: ``documents`` and ``provenance`` tables, plus a
derived ``versions.csv`` linking preprints to published versions (see
``greylit.corpus.versions``; recomputed on every write).

Parquet keeps list and dict columns native (and is what to use past a few
thousand documents); CSV is always written too, with lists joined by
``" | "`` and dicts as JSON, so the corpus can be opened in any spreadsheet.
``read_corpus`` reads Parquet when present and falls back to CSV.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .merge import Corpus
from .model import Document, ProvenanceRecord
from .versions import version_links

LIST_SEP = " | "
_LIST_COLS = ["authors", "affiliations", "funders", "grant_ids", "references", "sources", "source_batch"]
_DICT_COLS = ["external_ids", "flags", "author_ids"]  # stored as JSON text


def documents_frame(docs: list[Document]) -> pd.DataFrame:
    """Documents as a DataFrame with native list/dict columns, plus one
    boolean column per flag (``flag_<name>``) for easy filtering."""
    rows = [d.model_dump(mode="json") for d in docs]
    df = pd.DataFrame(rows, columns=list(Document.model_fields))
    flag_names = sorted({k for d in docs for k in d.flags})
    for name in flag_names:
        df[f"flag_{name}"] = [bool(d.flags.get(name, False)) for d in docs]
    return df


def write_corpus(corpus: Corpus, out_dir: str | Path, *, parquet: bool | None = None) -> dict[str, Path]:
    """Write ``documents`` and ``provenance`` (CSV always; Parquet too if
    ``pyarrow`` is installed, or if ``parquet=True``). Returns the paths
    written."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    docs = documents_frame(sorted(corpus.documents, key=lambda d: d.doc_id))
    prov = pd.DataFrame([p.model_dump() for p in corpus.provenance],
                        columns=list(ProvenanceRecord.model_fields))
    written: dict[str, Path] = {}

    if parquet is None:
        try:
            import pyarrow  # noqa: F401
            parquet = True
        except ImportError:
            parquet = False
    if parquet:
        written["documents_parquet"] = out / "documents.parquet"
        written["provenance_parquet"] = out / "provenance.parquet"
        docs_pq = docs.copy()
        for c in _DICT_COLS:  # Parquet maps need uniform value types; JSON keeps it simple
            docs_pq[c] = docs_pq[c].map(json.dumps)
        docs_pq.to_parquet(written["documents_parquet"], index=False)
        prov.to_parquet(written["provenance_parquet"], index=False)

    docs_csv = docs.copy()
    for c in _LIST_COLS:
        docs_csv[c] = docs_csv[c].map(lambda v: LIST_SEP.join(v) if isinstance(v, list) else v)
    for c in _DICT_COLS:
        docs_csv[c] = docs_csv[c].map(json.dumps)
    written["versions_csv"] = out / "versions.csv"
    version_links(corpus.documents).to_csv(written["versions_csv"], index=False)
    written["documents_csv"] = out / "documents.csv"
    written["provenance_csv"] = out / "provenance.csv"
    docs_csv.to_csv(written["documents_csv"], index=False)
    prov.to_csv(written["provenance_csv"], index=False)
    return written


def read_corpus(in_dir: str | Path) -> Corpus:
    """Read a corpus written by ``write_corpus``."""
    d = Path(in_dir)
    if (d / "documents.parquet").exists():
        docs = pd.read_parquet(d / "documents.parquet")
        prov = pd.read_parquet(d / "provenance.parquet")
        for c in _LIST_COLS:
            if c not in docs.columns:
                docs[c] = None
            docs[c] = docs[c].map(lambda v: [] if v is None else list(v))
    else:
        docs = pd.read_csv(d / "documents.csv", dtype=str, keep_default_na=False)
        prov = pd.read_csv(d / "provenance.csv", dtype=str, keep_default_na=False)
        for c in _LIST_COLS:
            if c not in docs.columns:
                docs[c] = ""
            docs[c] = docs[c].map(lambda v: [x for x in str(v).split(LIST_SEP) if x] if v else [])
    for c in _DICT_COLS:
        if c not in docs.columns:  # older corpus written before this field existed
            docs[c] = ""
        empty = [] if c == "author_ids" else {}
        docs[c] = docs[c].map(lambda v, e=empty: json.loads(v) if isinstance(v, str) and v else type(e)())

    # Columns a newer schema added are filled with the field's default, so a
    # corpus written by an older version still loads (and can seed IDs).
    fields = [f for f in Document.model_fields if f in docs.columns]
    documents = []
    for rec in docs[fields].to_dict("records"):
        documents.append(Document(**{k: _none_if_blank(v) for k, v in rec.items()}))
    provenance = [
        ProvenanceRecord(**{k: _none_if_blank(v) for k, v in rec.items()})
        for rec in prov[list(ProvenanceRecord.model_fields)].to_dict("records")
    ]
    return Corpus(documents=documents, provenance=provenance)


def _none_if_blank(v):
    if isinstance(v, (list, dict)):
        return v
    if v is None or (isinstance(v, float) and pd.isna(v)) or v == "":
        return None
    return v
