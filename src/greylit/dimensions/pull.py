"""Config-driven Dimensions pulls.

A pull config (YAML) lists named queries; each writes the raw records it
retrieves to ``<output>/<name>.jsonl`` plus a ``<name>.meta.json`` with the
exact DSL, record count and timestamp, so every pull is re-runnable and
auditable as the corpus and control population grow::

    output: dimensions/
    cache: dimensions/.cache        # optional; makes interrupted pulls resumable
    fields: basics+extras+authors+funders+supporting_grant_ids+funding_section+acknowledgements+reference_ids
    pulls:
      - name: corpus_by_doi         # publications for DOIs in a corpus
        dois_from_corpus: corpus/     # or dois_file: dois.txt (one per line)
      - name: treated_histories     # full histories of researchers
        researchers_from: corpus/authorships.csv     # its `dimensions` column
        years: [2016, 2025]
      - name: control_population    # raw DSL filter, e.g. venues
        where: 'journal.title = "Health Security" and year in [2016:2025]'

Batch sizes keep each ``in [...]`` list well under the DSL's query-length
limits.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pandas as pd
import yaml

from .client import DimensionsClient

DEFAULT_FIELDS = ("basics+extras+authors+funders+supporting_grant_ids+funding_section+acknowledgements"
                  "+reference_ids+date_online+type+document_type")
DOI_BATCH = 200
RESEARCHER_BATCH = 100


def _quote_list(values) -> str:
    return "[" + ", ".join(json.dumps(str(v)) for v in values) + "]"


def where_doi_in(dois) -> list[str]:
    dois = sorted({d for d in dois if d})
    return [f"where doi in {_quote_list(dois[i:i + DOI_BATCH])}" for i in range(0, len(dois), DOI_BATCH)]


def where_researchers_in(ids, years: tuple[int, int] | None = None) -> list[str]:
    ids = sorted({i for i in ids if i})
    yr = f" and year in [{years[0]}:{years[1]}]" if years else ""
    return [f"where researchers.id in {_quote_list(ids[i:i + RESEARCHER_BATCH])}{yr}"
            for i in range(0, len(ids), RESEARCHER_BATCH)]


def check_researchers(client: DimensionsClient, ids) -> pd.DataFrame:
    """Dimensions retires, redirects and splits researcher IDs over time
    (docs: "Obsolete researchers"). Returns ``id, obsolete, redirect`` for
    each ID, so stored IDs can be updated before a re-pull."""
    rows = []
    ids = sorted({i for i in ids if i})
    for i in range(0, len(ids), RESEARCHER_BATCH):
        data = client.query(f"search researchers where id in {_quote_list(ids[i:i + RESEARCHER_BATCH])} "
                            f"return researchers[id+obsolete+redirect] limit {RESEARCHER_BATCH}")
        for r in data.get("researchers") or []:
            redirect = r.get("redirect") or []
            rows.append({"id": r.get("id"), "obsolete": bool(r.get("obsolete")),
                         "redirect": "; ".join(redirect) if isinstance(redirect, list) else redirect})
    return pd.DataFrame(rows, columns=["id", "obsolete", "redirect"])


def run_pulls(config: dict | str | Path, client: DimensionsClient | None = None) -> dict[str, dict]:
    """Run every pull in a config; returns ``{name: meta}``."""
    if not isinstance(config, dict):
        p = Path(config)
        config = {**yaml.safe_load(p.read_text(encoding="utf-8")), "_base": p.parent}
    base = Path(config.get("_base", "."))

    def resolve(x) -> Path:
        x = Path(x)
        return x if x.is_absolute() else base / x

    out_dir = resolve(config.get("output", "dimensions"))
    out_dir.mkdir(parents=True, exist_ok=True)
    if client is None:
        client = DimensionsClient(cache_dir=resolve(config["cache"]) if config.get("cache") else None)
    fields = config.get("fields", DEFAULT_FIELDS)
    results = {}
    for i, pull in enumerate(config.get("pulls") or []):
        name = pull.get("name") or f"pull_{i + 1}"
        filters = _filters_for(pull, resolve)
        n, ids = 0, set()
        with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as fh:
            for flt in filters:
                for rec in client.query_all(flt, source=pull.get("source", "publications"),
                                            fields=pull.get("fields", fields),
                                            page_size=int(pull.get("page_size", 1000)),
                                            max_records=pull.get("max_records")):
                    if rec.get("id") in ids:
                        continue
                    ids.add(rec.get("id"))
                    fh.write(json.dumps(rec) + "\n")
                    n += 1
        meta = {"name": name, "records": n, "queries": filters, "fields": pull.get("fields", fields),
                "pulled_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "requests_so_far": client.n_requests}
        (out_dir / f"{name}.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        results[name] = meta
    return results


def _filters_for(pull: dict, resolve) -> list[str]:
    if "where" in pull:
        return [pull["where"] if pull["where"].lstrip().startswith(("where", "for", "in "))
                else f"where {pull['where']}"]
    if "dois" in pull:
        return where_doi_in(pull["dois"])
    if "dois_file" in pull:  # one DOI per line; blank lines and #comments ignored
        lines = resolve(pull["dois_file"]).read_text(encoding="utf-8").splitlines()
        return where_doi_in(x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#"))
    if "dois_from_corpus" in pull:
        from greylit.corpus import read_corpus

        return where_doi_in(d.doi for d in read_corpus(resolve(pull["dois_from_corpus"])).documents)
    if "researchers" in pull or "researchers_from" in pull:
        ids = list(pull.get("researchers") or [])
        if "researchers_from" in pull:
            df = pd.read_csv(resolve(pull["researchers_from"]), dtype=str)
            col = pull.get("researcher_column", "dimensions")
            ids += [x for v in df[col].dropna() for x in str(v).split("; ")]
        years = tuple(pull["years"]) if pull.get("years") else None
        return where_researchers_in(ids, years)
    raise ValueError(f"pull {pull.get('name')!r} needs one of: where, dois, dois_file, dois_from_corpus, researchers, "
                     "researchers_from")
