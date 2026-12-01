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
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .adapters import ADAPTERS
from .io import read_corpus, write_corpus
from .merge import AddReport, Corpus, CorpusBuilder


@dataclass
class BuildResult:
    corpus: Corpus
    reports: list[AddReport]
    written: dict[str, Path]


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
    written = write_corpus(corpus, resolve(cfg.get("output", "corpus"))) if write else {}
    return BuildResult(corpus=corpus, reports=reports, written=written)
