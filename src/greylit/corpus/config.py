"""Build a corpus from a YAML (or JSON) config file.

Example (``docs/examples/corpus.example.yaml`` has a fuller one)::

    output: corpus/
    keep_ids_from: corpus/          # optional: a previous build, so IDs stay stable
    priority: [tracker, scopus, dimensions, pubmed, extraction_log]
    fuzzy_title_threshold: 95       # null to disable fuzzy title matching
    sources:
      - adapter: tracker
        path: exports/tracker_2026-11-30.csv
        source_batch: notion_2026-11-30
        options:
          flags:
            bsai_focus: BSAI Focus
            bsai_mention: BSAI Mention
      - adapter: scopus
        path: exports/scopus_aixbio.csv
        source_batch: scopus_2026-03
      - adapter: dimensions
        path: exports/dimensions_followup.csv
        source_batch: dimensions_2026-03

Sources are added in the order listed. Relative paths resolve against the
config file's directory.

Optional ``checks`` run the reconciliation report (``greylit.corpus.reconcile``)
after every build, writing to ``<output>/reconciliation/<name>/``::

    checks:
      - name: bsai_focus
        reference: tracker          # documents in this source ...
        flag: bsai_focus            # ... and/or with this flag
        doc_types:                  # what each source is expected to hold
          pubmed: [journal]
          scopus: [journal, conference, book, preprint]
        min_expected: 3
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .adapters import ADAPTERS
from .io import read_corpus, write_corpus
from .merge import AddReport, Corpus, CorpusBuilder
from .reconcile import ReconcileReport, reconcile, write_report


@dataclass
class BuildResult:
    corpus: Corpus
    reports: list[AddReport]
    written: dict[str, Path]
    checks: dict[str, ReconcileReport] = field(default_factory=dict)


def load_config(path: str | Path) -> dict:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        cfg = json.loads(text)
    else:
        import yaml

        cfg = yaml.safe_load(text)
    if not isinstance(cfg, dict) or not cfg.get("sources"):
        raise ValueError(f"{p}: a corpus config needs a non-empty `sources` list.")
    cfg["_base"] = p.parent
    return cfg


def build_from_config(cfg: dict | str | Path, *, write: bool = True) -> BuildResult:
    if not isinstance(cfg, dict):
        cfg = load_config(cfg)
    base = Path(cfg.get("_base", "."))

    def resolve(p) -> Path:
        p = Path(p)
        return p if p.is_absolute() else base / p

    existing = None
    if cfg.get("keep_ids_from") and resolve(cfg["keep_ids_from"]).joinpath("documents.csv").exists():
        existing = read_corpus(resolve(cfg["keep_ids_from"]))

    builder = CorpusBuilder(
        existing=existing,
        priority=cfg.get("priority"),
        fuzzy_threshold=cfg.get("fuzzy_title_threshold", 95.0),
    )
    reports = []
    for i, src in enumerate(cfg["sources"]):
        name = src.get("adapter")
        if name not in ADAPTERS:
            raise ValueError(f"sources[{i}]: unknown adapter {name!r}; choose from {sorted(ADAPTERS)}.")
        if "path" not in src or "source_batch" not in src:
            raise ValueError(f"sources[{i}] ({name}): `path` and `source_batch` are required.")
        records = ADAPTERS[name](resolve(src["path"]), **(src.get("options") or {}))
        source = src.get("source", "tracker" if name == "table" else name)
        reports.append(builder.add(records, source=source, source_batch=str(src["source_batch"])))

    corpus = builder.result()
    out_dir = resolve(cfg.get("output", "corpus"))
    written = write_corpus(corpus, out_dir) if write else {}

    checks = {}
    for i, chk in enumerate(cfg.get("checks") or []):
        name = chk.get("name") or f"check_{i + 1}"
        params = {k: chk[k] for k in ("reference", "flag", "sources", "doc_types", "drop_ratio", "min_expected")
                  if k in chk}
        checks[name] = reconcile(corpus, **params)
        if write:
            for label, path in write_report(checks[name], out_dir / "reconciliation" / name).items():
                written[f"check_{name}_{label}"] = path
    return BuildResult(corpus=corpus, reports=reports, written=written, checks=checks)
