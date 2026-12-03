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
      - name: control_venue_papers  # or venues by Dimensions journal ID
        journals_file: control_venues.csv   # `journal_id` column; rows with include=false skipped
        years: [2016, 2021]
        split_years: true           # one query per year (keeps each under the paging cap)
      - name: control_counts        # per-researcher publication counts
        kind: researcher_counts
        researchers_from_pull: control_venue_papers
        exclude_from: treated_researchers.csv   # its `dimensions` column
        years: [2016, 2021]
      - name: control_histories
        researchers_from: control_counts.csv    # resolved in `output` if not found
        researcher_column: id
        filter: n_pubs >= 3         # pandas query on that CSV
        years: [2016, 2025]

Batch sizes keep each ``in [...]`` list well under the DSL's query-length
limits.
"""

from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path

import pandas as pd
import yaml

from .client import DimensionsClient, DimensionsError

DEFAULT_FIELDS = ("basics+extras+authors+funders+supporting_grant_ids+funding_section+acknowledgements"
                  "+reference_ids+date_online+type+document_type+category_for")
DOI_BATCH = 200
RESEARCHER_BATCH = 100
JOURNAL_BATCH = 100
COUNT_BATCH = 20
PROFILE_BATCH = 200
FACET_LIMIT = 1000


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


def where_journals_in(ids, years: tuple[int, int] | None = None, split_years: bool = False) -> list[str]:
    ids = sorted({i for i in ids if i})
    if split_years and years:
        yrs = [f" and year = {y}" for y in range(years[0], years[1] + 1)]
    else:
        yrs = [f" and year in [{years[0]}:{years[1]}]" if years else ""]
    return [f"where journal.id in {_quote_list(ids[i:i + JOURNAL_BATCH])}{yr}"
            for yr in yrs for i in range(0, len(ids), JOURNAL_BATCH)]


def researcher_ids(records, *, lead_only: bool = False) -> dict[str, int]:
    """{researcher id: number of records it appears on} over Dimensions
    publication records (their ``researchers`` field, or the
    ``researcher_id`` of each author).

    ``lead_only`` keeps only the first and last author of each record (the
    memo's "corresponding/senior authors"); it needs the ordered ``authors``
    list, and a record whose lead authors have no researcher ID contributes
    nothing."""
    out: dict[str, int] = {}
    for r in records:
        if lead_only:
            authors = [a for a in r.get("authors") or [] if isinstance(a, dict)]
            ids = {a.get("researcher_id") for a in (authors[:1] + authors[-1:])}
        else:
            ids = {x.get("id") for x in r.get("researchers") or [] if isinstance(x, dict)}
            ids |= {a.get("researcher_id") for a in r.get("authors") or [] if isinstance(a, dict)}
        for i in ids - {None, ""}:
            out[i] = out.get(i, 0) + 1
    return out


def _jsonl(path: Path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def _id_set(path: Path, column: str) -> set[str]:
    df = pd.read_csv(path, dtype=str)
    return {x for v in df[column].dropna() for x in str(v).split("; ")}


def count_publications(client: DimensionsClient, ids, years: tuple[int, int] | None = None,
                       batch: int = COUNT_BATCH, failed: list | None = None) -> dict[str, int | None]:
    """{researcher id: publications in ``years``}, from the ``researchers``
    facet of a publications search, ``batch`` IDs per query.

    A facet returns at most 1000 researchers, ranked by count; in a batch
    whose papers have many coauthors, a target with few papers can fall
    off the end. Those IDs are re-counted singly. A facet that times out
    (HTTP 408) is halved; a single researcher is counted with a plain
    ``total_count`` query instead, which does not aggregate coauthors
    (facets over consortium papers with thousands of authors time out
    even for one researcher). An ID that still cannot be counted gets
    ``None`` and is appended to ``failed``, so one bad ID never stops a
    long pull. IDs with no publications in the range get 0."""
    ids = sorted({i for i in ids if i})
    yr = f" and year in [{years[0]}:{years[1]}]" if years else ""
    out: dict[str, int | None] = {}

    def facet(chunk) -> dict[str, int]:
        data = client.query(f"search publications where researchers.id in {_quote_list(chunk)}{yr} "
                            f"return researchers limit {FACET_LIMIT}", timeout_retries=1)
        return {r.get("id"): int(r.get("count") or 0) for r in data.get("researchers") or []}

    def total(x: str) -> int | None:
        try:
            data = client.query(f'search publications where researchers.id = "{x}"{yr} '
                                f"return publications[id] limit 1")
        except DimensionsError:
            if failed is not None:
                failed.append(x)
            return None
        return int((data.get("_stats") or {}).get("total_count") or 0)

    def count_chunk(chunk) -> None:
        if len(chunk) == 1:
            out[chunk[0]] = total(chunk[0])
            return
        try:
            got = facet(chunk)
        except DimensionsError as exc:
            if getattr(exc, "status", None) != 408:
                raise
            mid = len(chunk) // 2
            count_chunk(chunk[:mid])
            count_chunk(chunk[mid:])
            return
        missing = []
        for x in chunk:
            if x in got:
                out[x] = got[x]
            else:
                missing.append(x)
        if len(got) < FACET_LIMIT:  # facet not truncated: absent means none in range
            out.update({x: 0 for x in missing})
            return
        for x in missing:
            out[x] = total(x)

    for i in range(0, len(ids), batch):
        count_chunk(ids[i:i + batch])
    return out


def where_ids_in(ids, batch: int = RESEARCHER_BATCH) -> list[str]:
    """Filters on an entity source's own ``id`` (researchers, organizations)."""
    ids = sorted({i for i in ids if i})
    return [f"where id in {_quote_list(ids[i:i + batch])}" for i in range(0, len(ids), batch)]


_ENTITY_ID = re.compile(r"\b(grid\.\d+\.[0-9a-f]+|ur\.\d+\.\d+)\b")


def ids_in_records(path: Path, fields: list[str], prefix: str | None = None) -> set[str]:
    """Entity IDs (GRID organisation or researcher IDs) found anywhere in
    the given fields of an earlier pull's records, optionally only those
    starting with ``prefix`` (e.g. ``grid.``)."""
    out: set[str] = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                for f in fields:
                    out.update(_ENTITY_ID.findall(json.dumps(r.get(f))))
    return {i for i in out if i.startswith(prefix)} if prefix else out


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


def run_pulls(config: dict | str | Path, client: DimensionsClient | None = None,
              progress=None) -> dict[str, dict]:
    """Run every pull in a config; returns ``{name: meta}``.

    ``progress(message)`` (optional) is called as each step starts and
    finishes, and every few query batches, so a long pull shows where it
    is. Entity pulls (``source: researchers`` / ``organizations``) also
    write ``<name>.csv`` with their scalar fields, so later steps can
    filter on them (``researchers_from: <name>.csv`` + ``filter``)."""
    say = progress or (lambda msg: None)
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
        if pull.get("kind") == "researcher_counts":
            say(f"[{name}] counting researchers' publications")
            results[name] = _researcher_counts(pull, name, client, out_dir, resolve)
            say(f"[{name}] done: {results[name]['researchers']} researchers")
            continue
        filters = _filters_for(pull, resolve, out_dir)
        source = pull.get("source", "publications")
        say(f"[{name}] {len(filters)} queries on {source}")
        n, ids = 0, set()
        entity_rows = []
        started = time.monotonic()
        every = max(1, len(filters) // 20)
        with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as fh:
            for k, flt in enumerate(filters):
                if k and k % every == 0:
                    el = time.monotonic() - started
                    eta = el / k * (len(filters) - k)
                    say(f"[{name}] {k}/{len(filters)} queries, {n} records, ~{eta / 60:.0f} min left")
                for rec in client.query_all(flt, source=pull.get("source", "publications"),
                                            fields=pull.get("fields", fields),
                                            page_size=int(pull.get("page_size", 1000)),
                                            max_records=pull.get("max_records")):
                    if rec.get("id") in ids:
                        continue
                    ids.add(rec.get("id"))
                    fh.write(json.dumps(rec) + "\n")
                    if source != "publications":
                        entity_rows.append({k: v for k, v in rec.items() if not isinstance(v, (dict, list))})
                    n += 1
        if source != "publications":
            pd.DataFrame(entity_rows).to_csv(out_dir / f"{name}.csv", index=False)
        say(f"[{name}] done: {n} records")
        meta = {"name": name, "records": n, "queries": filters, "fields": pull.get("fields", fields),
                "pulled_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "requests_so_far": client.n_requests}
        (out_dir / f"{name}.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        results[name] = meta
    return results


def _researcher_counts(pull: dict, name: str, client: DimensionsClient, out_dir: Path, resolve) -> dict:
    """A ``kind: researcher_counts`` step: the researchers on an earlier
    pull's records (minus ``exclude_from``), each with how many of those
    records they appear on (``n_source``) and their total publications in
    ``years`` (``n_pubs``), written to ``<name>.csv``."""
    src = out_dir / f"{pull['researchers_from_pull']}.jsonl"
    with open(src, encoding="utf-8") as fh:
        seen = researcher_ids(json.loads(line) for line in fh if line.strip())
    excluded = set()
    if pull.get("exclude_from"):
        df = pd.read_csv(_find(pull["exclude_from"], resolve, out_dir), dtype=str)
        col = pull.get("exclude_column", "dimensions")
        excluded = {x for v in df[col].dropna() for x in str(v).split("; ")}
    ids = sorted(set(seen) - excluded)
    years = tuple(pull["years"]) if pull.get("years") else None
    failed: list[str] = []
    counts = count_publications(client, ids, years, batch=int(pull.get("batch", COUNT_BATCH)), failed=failed)
    out = pd.DataFrame({"id": ids, "n_source": [seen[i] for i in ids], "n_pubs": [counts.get(i) for i in ids]})
    out["n_pubs"] = out["n_pubs"].astype("Int64")
    out.to_csv(out_dir / f"{name}.csv", index=False)
    meta = {"name": name, "kind": "researcher_counts", "source": src.name, "researchers": len(ids),
            "excluded": len(set(seen) & excluded), "years": list(years) if years else None,
            "count_failed": failed,
            "pulled_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "requests_so_far": client.n_requests}
    (out_dir / f"{name}.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def _find(path, resolve, out_dir: Path) -> Path:
    """A file relative to the config, or else in the output directory
    (where an earlier step of the same config wrote it)."""
    p = resolve(path)
    return p if p.exists() or Path(path).is_absolute() else out_dir / path


def _filters_for(pull: dict, resolve, out_dir: Path | None = None) -> list[str]:
    out_dir = out_dir or resolve(".")
    years = tuple(pull["years"]) if pull.get("years") else None
    entity = pull.get("source", "publications") != "publications"
    if "ids_file" in pull:  # entity IDs, one per line
        lines = resolve(pull["ids_file"]).read_text(encoding="utf-8").splitlines()
        return where_ids_in(x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#"))
    if "researchers_from_pull" in pull:  # researchers on an earlier pull's records
        seen = researcher_ids(_jsonl(out_dir / f"{pull['researchers_from_pull']}.jsonl"),
                              lead_only=bool(pull.get("lead_only")))
        if pull.get("exclude_from"):
            excl = _id_set(_find(pull["exclude_from"], resolve, out_dir), pull.get("exclude_column", "dimensions"))
            seen = {k: v for k, v in seen.items() if k not in excl}
        if entity:
            return where_ids_in(seen, batch=int(pull.get("batch", PROFILE_BATCH)))
        return where_researchers_in(seen, years)
    if "ids_from_pull" in pull:  # e.g. organisations named in a researchers pull
        found: set[str] = set()
        srcs = pull["ids_from_pull"] if isinstance(pull["ids_from_pull"], list) else [pull["ids_from_pull"]]
        for src in srcs:
            found |= ids_in_records(out_dir / f"{src}.jsonl", list(pull["id_fields"]), pull.get("id_prefix"))
        return where_ids_in(found, batch=int(pull.get("batch", PROFILE_BATCH)))
    if "journals" in pull or "journals_file" in pull:
        ids = list(pull.get("journals") or [])
        if "journals_file" in pull:
            df = pd.read_csv(resolve(pull["journals_file"]), dtype=str)
            if "include" in df.columns:
                df = df[df["include"].str.lower().isin(["true", "1", "yes"])]
            ids += list(df[pull.get("journal_column", "journal_id")].dropna())
        return where_journals_in(ids, years, bool(pull.get("split_years")))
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
            df = pd.read_csv(_find(pull["researchers_from"], resolve, out_dir))
            if pull.get("filter"):
                df = df.query(pull["filter"])
            df = df.astype(str).where(df.notna(), None)
            col = pull.get("researcher_column", "dimensions")
            ids += [x for v in df[col].dropna() for x in str(v).split("; ")]
        if entity:  # researcher profiles: filter on the source's own id
            return where_ids_in(ids, batch=int(pull.get("batch", PROFILE_BATCH)))
        return where_researchers_in(ids, years)
    raise ValueError(f"pull {pull.get('name')!r} needs one of: where, dois, dois_file, dois_from_corpus, researchers, "
                     "researchers_from, journals, journals_file, ids_from_pull (or kind: researcher_counts)")
