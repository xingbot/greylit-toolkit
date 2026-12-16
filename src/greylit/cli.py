"""Command-line interface for greylit-toolkit.

    greylit extract URL --title "Report Title" --out out.xlsx
    greylit extract-batch tracker.csv --out out.xlsx
    greylit merge --pubmed pubmed.csv --dimensions dimensions.xlsx \\
        --greylit out.xlsx --out corpus.xlsx --graph citations.graphml
    greylit corpus build corpus.yaml
    greylit corpus check corpus/ --reference tracker --flag bsai_focus
    greylit corpus authors corpus/

Run `greylit COMMAND --help` for details on any command.
"""

from __future__ import annotations

import sys
from pathlib import Path

import click
import pandas as pd

from greylit.entities import build_organizations, build_people
from greylit.export import (
    write_corpus_workbook,
    write_extraction_workbook,
    write_network_tables,
)
from greylit.extract import extract_citations
from greylit.ingest import (
    load_dimensions_export,
    load_extraction_workbook,
    load_pubmed_export,
    load_scopus_export,
)
from greylit.models import Citation, ExtractionLogEntry, Publication
from greylit.network import (
    build_cocitation_graph,
    build_corpus_tables,
    export_graphml,
    most_cited,
)


@click.group()
def main() -> None:
    """greylit-toolkit: citation extraction and literature-mapping pipeline."""


@main.command()
@click.argument("url")
@click.option("--title", required=True, help="Document title, for the log/citation rows.")
@click.option("--doc-kind", default="report", help='e.g. "report", "working paper", "policy brief".')
@click.option("--source-type", default=None)
@click.option("--publisher", default=None)
@click.option("--model", default="claude-sonnet-4-5-20250929", show_default=True)
@click.option("--out", "out_path", required=True, type=click.Path(), help="Output .xlsx path.")
def extract(url: str, title: str, doc_kind: str, source_type: str | None, publisher: str | None, model: str, out_path: str) -> None:
    """Extract citations from a single document URL."""
    click.echo(f"Fetching and extracting: {url}")
    result = extract_citations(
        url, doc_title=title, doc_kind=doc_kind, source_type=source_type, publisher=publisher, model=model
    )
    write_extraction_workbook(out_path, [result.log_entry], result.citations)
    click.echo(
        f"Status: {result.log_entry.status.value} | regime: {result.log_entry.citation_regime.value} | "
        f"{len(result.citations)} citations -> {out_path}"
    )


@main.command("extract-batch")
@click.argument("tracker_csv", type=click.Path(exists=True))
@click.option("--url-col", default="url", show_default=True)
@click.option("--title-col", default="title", show_default=True)
@click.option("--source-type-col", default=None)
@click.option("--publisher-col", default=None)
@click.option("--model", default="claude-sonnet-4-5-20250929", show_default=True)
@click.option("--out", "out_path", required=True, type=click.Path(), help="Output .xlsx path.")
def extract_batch(
    tracker_csv: str,
    url_col: str,
    title_col: str,
    source_type_col: str | None,
    publisher_col: str | None,
    model: str,
    out_path: str,
) -> None:
    """Extract citations for every row of a CSV tracker (one URL per row).

    A failed document does not stop the batch — its log entry records the
    failure and the batch continues, so one bad URL doesn't cost you the
    rest of an overnight run.
    """
    df = pd.read_csv(tracker_csv)
    all_log_entries: list[ExtractionLogEntry] = []
    all_citations: list[Citation] = []

    for i, row in df.iterrows():
        url = row[url_col]
        title = row[title_col]
        click.echo(f"[{i + 1}/{len(df)}] {title}")
        try:
            result = extract_citations(
                url,
                doc_title=title,
                source_type=row.get(source_type_col) if source_type_col else None,
                publisher=row.get(publisher_col) if publisher_col else None,
                model=model,
            )
            all_log_entries.append(result.log_entry)
            all_citations.extend(result.citations)
        except Exception as exc:  # noqa: BLE001 - batch continues regardless of failure cause
            click.echo(f"  failed: {exc}", err=True)
            all_log_entries.append(
                ExtractionLogEntry(doc_title=title, url_used=url, status="blocked", notes=str(exc))
            )

    write_extraction_workbook(out_path, all_log_entries, all_citations)
    click.echo(f"Done: {len(all_citations)} citations across {len(df)} documents -> {out_path}")


def _load_sources(
    pubmed_path: str | None,
    dimensions_path: str | None,
    greylit_path: str | None,
    scopus_path: str | None = None,
) -> tuple[list[Publication], list[Citation]]:
    """Shared loading logic for `merge` and `export-network`: ingest
    whichever of PubMed / Dimensions / Scopus / greylit-extract sources were
    given and return the combined `(publications, citations)` lists."""
    publications: list[Publication] = []
    citations: list[Citation] = []

    if pubmed_path:
        pubs = load_pubmed_export(pubmed_path)
        publications.extend(pubs)
        click.echo(f"PubMed: {len(pubs)} publications")

    if dimensions_path:
        pubs, cits = load_dimensions_export(dimensions_path)
        publications.extend(pubs)
        citations.extend(cits)
        click.echo(f"Dimensions: {len(pubs)} publications, {len(cits)} resolved citations")

    if scopus_path:
        pubs, cits = load_scopus_export(scopus_path)
        publications.extend(pubs)
        citations.extend(cits)
        click.echo(f"Scopus: {len(pubs)} publications, {len(cits)} reference-list citations")

    if greylit_path:
        _, cits = load_extraction_workbook(greylit_path)
        citations.extend(cits)
        click.echo(f"greylit-extract: {len(cits)} citations")

    return publications, citations


@main.command()
@click.option("--pubmed", "pubmed_path", type=click.Path(exists=True), default=None)
@click.option("--dimensions", "dimensions_path", type=click.Path(exists=True), default=None)
@click.option("--scopus", "scopus_path", type=click.Path(exists=True), default=None)
@click.option("--greylit", "greylit_path", type=click.Path(exists=True), default=None)
@click.option("--out", "out_path", required=True, type=click.Path(), help="Output corpus .xlsx path.")
@click.option("--graph", "graph_path", type=click.Path(), default=None, help="Optional cocitation GraphML export.")
@click.option("--fuzzy-threshold", default=90.0, show_default=True, help="Entity-resolution similarity threshold (0-100).")
def merge(
    pubmed_path: str | None,
    dimensions_path: str | None,
    scopus_path: str | None,
    greylit_path: str | None,
    out_path: str,
    graph_path: str | None,
    fuzzy_threshold: float,
) -> None:
    """Merge PubMed / Dimensions / Scopus / greylit-extract outputs into one
    corpus workbook, with entity resolution and (optionally) a cocitation
    graph."""
    publications, citations = _load_sources(pubmed_path, dimensions_path, greylit_path, scopus_path)

    author_strings = [p.authors for p in publications if p.authors]
    people = build_people(author_strings, threshold=fuzzy_threshold)
    orgs = build_organizations([], threshold=fuzzy_threshold)  # no generic affiliation field yet; see docs

    write_corpus_workbook(out_path, publications=publications, people=people, orgs=orgs, citations=citations)
    click.echo(f"Corpus: {len(publications)} publications, {len(people)} resolved people -> {out_path}")

    if graph_path and citations:
        graph = build_cocitation_graph(citations)
        export_graphml(graph, graph_path)
        click.echo(f"Cocitation graph: {graph.number_of_nodes()} nodes, {graph.number_of_edges()} edges -> {graph_path}")
        top = most_cited(citations, top_n=10)
        click.echo("Most-cited works:")
        for title, count in top:
            click.echo(f"  {count:>3}  {title}")


@main.command("export-network")
@click.option("--pubmed", "pubmed_path", type=click.Path(exists=True), default=None)
@click.option("--dimensions", "dimensions_path", type=click.Path(exists=True), default=None)
@click.option("--scopus", "scopus_path", type=click.Path(exists=True), default=None)
@click.option("--greylit", "greylit_path", type=click.Path(exists=True), default=None)
@click.option(
    "--out-dir", "out_dir", required=True, type=click.Path(),
    help="Directory to write documents.parquet / citation_edges.parquet (+ .csv for small corpora) into.",
)
@click.option(
    "--csv-threshold", default=5000, show_default=True,
    help="Also write a .csv copy of any table at or below this many rows.",
)
def export_network(
    pubmed_path: str | None,
    dimensions_path: str | None,
    scopus_path: str | None,
    greylit_path: str | None,
    out_dir: str,
    csv_threshold: int,
) -> None:
    """Merge sources and write Parquet (+ small-corpus CSV) vertex/edge
    tables for R/igraph bibliometric analysis — see r/ in this repo.

    Unlike `merge`'s GraphML export, this resolves a cited work against the
    corpus's own publications wherever possible (shared DOI/PMID/title), so
    internal citations collapse onto one graph node instead of duplicating
    it (see `greylit.network.build_corpus_tables`). Requires the `parquet`
    extra: `pip install greylit-toolkit[parquet]`.
    """
    publications, citations = _load_sources(pubmed_path, dimensions_path, greylit_path, scopus_path)
    if not citations:
        raise click.ClickException("No citations loaded — need at least --dimensions or --greylit.")

    vertices, edges = build_corpus_tables(publications, citations)
    written = write_network_tables(out_dir, vertices, edges, csv_threshold=csv_threshold)

    n_corpus = int((vertices["kind"] == "corpus").sum())
    n_external = int((vertices["kind"] == "external").sum())
    click.echo(
        f"{len(vertices)} vertices ({n_corpus} corpus, {n_external} external), "
        f"{len(edges)} edges"
    )
    for label, path in written.items():
        click.echo(f"  {label}: {path}")



@main.group()
def corpus() -> None:
    """Canonical document table: build it from source exports."""


@corpus.command("build")
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False))
def corpus_build(config_path: str) -> None:
    """Build the canonical document table from a YAML/JSON corpus config.

    Writes documents, provenance and versions tables to the config's
    `output` directory, and prints what each source contributed. See
    docs/examples/corpus.example.yaml.
    """
    from greylit.corpus import build_from_config

    try:
        res = build_from_config(config_path)
    except (ValueError, KeyError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc)) from exc
    for r in res.reports:
        methods = ", ".join(f"{k} {v}" for k, v in sorted(r.by_method.items(), key=lambda kv: -kv[1]))
        click.echo(f"{r.source:15s} {r.source_batch:24s} {r.n_records:6d} records: "
                   f"{r.n_new} new, {r.n_matched} matched ({methods})")
    click.echo(f"{len(res.corpus.documents)} documents, {len(res.corpus.provenance)} provenance rows")
    for name, rep in res.checks.items():
        click.echo(f"\nCheck '{name}':")
        for line in rep.summary:
            click.echo(f"  {line}")
    for label, path in res.written.items():
        click.echo(f"  {label}: {path}")


@corpus.command("check")
@click.argument("corpus_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--reference", default=None, help="Check coverage of documents found in this source (e.g. tracker).")
@click.option("--flag", default=None, help="Check coverage of documents with this flag (e.g. bsai_focus).")
@click.option("--source", "sources", multiple=True, help="Only check these sources (repeatable).")
@click.option("--expect", "expect", multiple=True,
              help="SOURCE=TYPE[,TYPE...]: document types SOURCE should hold, e.g. pubmed=journal.")
@click.option("--min-expected", default=5, show_default=True,
              help="Ignore year/source cells with fewer reference documents than this.")
@click.option("--out", "out_dir", default=None, type=click.Path(),
              help="Write coverage / gaps / year_anomalies / match_review CSVs and summary.md here.")
@click.option("--fail-on-gaps", is_flag=True,
              help="Exit with status 1 if any expected document is missing or any year anomaly is found.")
def corpus_check(corpus_dir, reference, flag, sources, expect, min_expected, out_dir, fail_on_gaps) -> None:
    """Coverage and gap report for a built corpus: which sources are missing
    which documents, and which years look incomplete."""
    from greylit.corpus import read_corpus, reconcile, write_report

    doc_types = {}
    for item in expect:
        if "=" not in item:
            raise click.BadParameter(f"{item!r}: expected SOURCE=TYPE[,TYPE...]", param_hint="--expect")
        src, types = item.split("=", 1)
        doc_types[src.strip()] = [t.strip() for t in types.split(",") if t.strip()]
    rep = reconcile(read_corpus(corpus_dir), reference=reference, flag=flag,
                    sources=list(sources) or None, doc_types=doc_types or None, min_expected=min_expected)
    for line in rep.summary:
        click.echo(line)
    if out_dir:
        for label, path in write_report(rep, out_dir).items():
            click.echo(f"  {label}: {path}")
    if fail_on_gaps and (len(rep.gaps) or len(rep.year_anomalies)):
        sys.exit(1)



@corpus.command("export-network")
@click.argument("corpus_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--funding", "funding_dir", default=None, type=click.Path(exists=True, file_okay=False),
              help="A `greylit funding build` output directory, to add roster columns to persons.")
@click.option("--out", "out_dir", required=True, type=click.Path(), help="Output directory.")
def corpus_export_network(corpus_dir: str, funding_dir: str | None, out_dir: str) -> None:
    """Write works / citation_edges / authorships / persons / versions tables
    (CSV, plus Parquet if pyarrow is installed) for the R package."""
    from greylit.corpus.export_network import export_network

    written = export_network(corpus_dir, out_dir, funding_dir=funding_dir)
    for label, path in written.items():
        if label.endswith("_csv"):
            with open(path, encoding="utf-8") as fh:
                n = sum(1 for _ in fh) - 1
            click.echo(f"{label[:-4]:16s} {n:8d} rows  {path}")


@corpus.command("authors")
@click.argument("corpus_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--openalex/--no-openalex", default=True, show_default=True,
              help="Look DOIs up in OpenAlex for author IDs and ORCIDs.")
@click.option("--cache", "cache_dir", default=None, type=click.Path(),
              help="OpenAlex response cache (default: CORPUS_DIR/.cache/openalex).")
@click.option("--mailto", default=None,
              help="Optional contact email for OpenAlex's polite pool. Never sent unless given.")
def corpus_authors(corpus_dir: str, openalex: bool, cache_dir: str | None, mailto: str | None) -> None:
    """Resolve the corpus's authors to durable person IDs.

    Writes authorships.csv (one row per document x author position, with
    ORCID / OpenAlex / Scopus / Dimensions IDs and a person_id),
    persons.csv, and person_candidates.csv (same-name pairs to review) into
    CORPUS_DIR. Person IDs from a previous persons.csv are kept.
    """
    from pathlib import Path

    from greylit.corpus import read_corpus
    from greylit.identity import (
        OpenAlexClient,
        read_persons,
        resolve_identities,
        write_identities,
    )

    client = None
    if openalex:
        client = OpenAlexClient(cache_dir or Path(corpus_dir) / ".cache" / "openalex", mailto=mailto)
    res = resolve_identities(read_corpus(corpus_dir), client=client,
                             existing_persons=read_persons(corpus_dir))
    for line in res.summary:
        click.echo(line)
    for label, path in write_identities(res, corpus_dir).items():
        click.echo(f"  {label}: {path}")



def _file_sheet(spec: str) -> tuple[str, str | None]:
    """"book.xlsx:grants" -> ("book.xlsx", "grants"); "grants.csv" -> (path, None)."""
    if ":" in spec and spec.rsplit(":", 1)[0].lower().endswith((".xlsx", ".xlsm", ".xls")):
        path, sheet = spec.rsplit(":", 1)
        return path, sheet
    return spec, None


@main.group()
def funding() -> None:
    """Funding-network linkage: grants -> organizations -> people."""


@funding.command("build")
@click.option("--grants", "grants_specs", multiple=True, required=True,
              help="Grants table, FILE.csv or BOOK.xlsx:SHEET (repeatable; overlapping rows are de-duplicated).")
@click.option("--grants-source", default=None,
              help="Funder name for grants files without a Source column, e.g. 'Coefficient Giving'.")
@click.option("--people", "people_spec", default=None, help="People sheet with person/affiliations columns.")
@click.option("--corpus", "corpus_dir", default=None, type=click.Path(exists=True, file_okay=False),
              help="Corpus directory: adds P2 persons/authorships (dated affiliations) and document funders.")
@click.option("--aliases", "aliases_path", default=None, type=click.Path(exists=True),
              help="YAML mapping of affiliation spellings to grant-recipient names.")
@click.option("--focus-area", "focus_areas", multiple=True, help="Only count grants in these focus areas.")
@click.option("--funder", "funders", multiple=True, help="Only count these funder keys (e.g. coefficient_giving).")
@click.option("--as-of", default=None, help="Ignore grants dated after this ISO date (a frozen pre-event roster).")
@click.option("--include-institution-wide", is_flag=True,
              help="Let grants to whole universities etc. place every affiliate in the roster.")
@click.option("--institution-wide", "extra_broad", multiple=True,
              help="Treat this recipient as institution-wide too (repeatable), e.g. a large think tank "
                   "whose grants should not place every staff member in the roster.")
@click.option("--out", "out_dir", required=True, type=click.Path(), help="Output directory.")
def funding_build(grants_specs, grants_source, people_spec, corpus_dir, aliases_path, focus_areas, funders,
                  as_of, include_institution_wide, extra_broad, out_dir) -> None:
    """Build person <-> funder <-> date <-> amount links and the funded-network roster."""
    from pathlib import Path

    import yaml

    from greylit.corpus import read_corpus
    from greylit.funding import (
        affiliations_from_authorships,
        affiliations_from_people_sheet,
        build_funding_network,
        combine_grants,
        load_grants,
        write_funding,
    )

    grants = combine_grants(*[load_grants(*_file_sheet(spec), source=grants_source, dataset=spec)
                              for spec in grants_specs])
    persons = corpus = None
    aff_tables = []
    if corpus_dir:
        corpus = read_corpus(corpus_dir)
        if (Path(corpus_dir) / "persons.csv").exists():
            persons = pd.read_csv(Path(corpus_dir) / "persons.csv", dtype=str)
            auth = pd.read_csv(Path(corpus_dir) / "authorships.csv", dtype=str)
            aff_tables.append(affiliations_from_authorships(auth, corpus))
    if people_spec:
        path, sheet = _file_sheet(people_spec)
        people = pd.read_excel(path, sheet_name=sheet or 0) if sheet or path.endswith(".xlsx") else pd.read_csv(path)
        aff_tables.append(affiliations_from_people_sheet(people, persons))
    if not aff_tables:
        raise click.ClickException("Need --people and/or --corpus (with persons from `greylit corpus authors`).")
    aliases = yaml.safe_load(Path(aliases_path).read_text()) if aliases_path else None
    res = build_funding_network(grants, pd.concat(aff_tables, ignore_index=True), corpus=corpus, aliases=aliases,
                                focus_areas=list(focus_areas) or None, funders=list(funders) or None,
                                as_of=as_of, include_institution_wide=include_institution_wide,
                                institution_wide=list(extra_broad) or None)
    for line in res.summary:
        click.echo(line)
    inputs = [_file_sheet(s)[0] for s in grants_specs] + ([_file_sheet(people_spec)[0]] if people_spec else [])
    for label, path in write_funding(res, grants, out_dir, inputs=inputs).items():
        click.echo(f"  {label}: {path}")



@main.group()
def events() -> None:
    """Event / trigger registry."""


@events.command("build")
@click.argument("events_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--roster", "roster_path", default=None, type=click.Path(exists=True),
              help="funded_roster.csv from `greylit funding build`.")
@click.option("--corpus", "corpus_dir", default=None, type=click.Path(exists=True, file_okay=False),
              help="Corpus directory, to fill event people from their documents' authors.")
@click.option("--buffer-months", default=6, show_default=True,
              help="Publication-lag buffer added to each window's start (memo: 6-8 months).")
@click.option("--out", "out_dir", required=True, type=click.Path(), help="Output directory.")
def events_build(events_path, roster_path, corpus_dir, buffer_months, out_dir) -> None:
    """Validate an events YAML, link each event's people to the funded-network
    roster, and write events.csv and event_windows.csv."""
    from pathlib import Path

    from greylit.corpus import read_corpus
    from greylit.events import event_windows, link_events, load_events

    try:
        ev = load_events(events_path)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    roster = pd.read_csv(roster_path) if roster_path else None
    linked = link_events(ev, roster, read_corpus(corpus_dir) if corpus_dir else None)
    windows = event_windows(ev, buffer_months=buffer_months)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    flat = linked.copy()
    for c in ("people", "documents", "sources", "all_people", "roster_people", "documents_not_in_corpus"):
        flat[c] = flat[c].map(lambda v: "; ".join(map(str, v)) if isinstance(v, list) else v)
    flat.to_csv(out / "events.csv", index=False)
    windows.assign(members=windows.members.map("; ".join)).to_csv(out / "event_windows.csv", index=False)
    for e in linked.to_dict("records"):
        status = {True: "IN funded network", False: "not in network", None: "unknown (no people)"}[
            e["author_in_funded_network"]]
        date = e["date"] if isinstance(e["date"], str) else "NO DATE"
        click.echo(f"{e['id'][:40]:40s} {date:12s} {e['tier']:9s} "
                   f"{e['n_in_roster']}/{e['n_people']} people on roster  [{status}]")
    if windows.attrs.get("excluded"):
        click.echo(f"Excluded from windows (undated / unverified / duplicate): {', '.join(windows.attrs['excluded'])}")
    click.echo(f"  events: {out / 'events.csv'}\n  windows: {out / 'event_windows.csv'}")



@main.group()
def dimensions() -> None:
    """Dimensions Analytics API pulls (key from DIMENSIONS_KEY or ~/.dimensions/dsl.ini)."""


@dimensions.command("pull")
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False))
def dimensions_pull(config_path: str) -> None:
    """Run every pull in a Dimensions pull config, writing <name>.jsonl and
    <name>.meta.json per pull. Add the JSONL to a corpus config with
    `adapter: dimensions_api`."""
    from greylit.dimensions import DimensionsError, run_pulls

    try:
        results = run_pulls(config_path, progress=lambda m: click.echo(m, err=True))
    except DimensionsError as exc:
        raise click.ClickException(str(exc)) from exc
    for name, meta in results.items():
        if meta.get("kind") == "researcher_counts":
            click.echo(f"{name:28s} {meta['researchers']:7d} researchers counted ({meta['excluded']} excluded, "
                       f"{len(meta.get('count_failed') or [])} could not be counted)")
        else:
            click.echo(f"{name:28s} {meta['records']:7d} records  ({len(meta['queries'])} queries)")


@dimensions.command("check-researchers")
@click.argument("authorships_csv", type=click.Path(exists=True, dir_okay=False))
@click.option("--out", "out_path", required=True, type=click.Path(), help="CSV of id, obsolete, redirect.")
def dimensions_check_researchers(authorships_csv: str, out_path: str) -> None:
    """Check stored Dimensions researcher IDs for obsolescence, redirects and splits."""
    from greylit.dimensions import DimensionsClient, DimensionsError, check_researchers

    ids = [x for v in pd.read_csv(authorships_csv, dtype=str)["dimensions"].dropna() for x in v.split("; ")]
    try:
        res = check_researchers(DimensionsClient(), ids)
    except DimensionsError as exc:
        raise click.ClickException(str(exc)) from exc
    res.to_csv(out_path, index=False)
    click.echo(f"{len(res)} researcher IDs checked; {int(res.obsolete.sum())} obsolete -> {out_path}")


if __name__ == "__main__":
    sys.exit(main())


@main.group()
def control() -> None:
    """Control-population candidates (treated vs control comparison)."""


@control.command("candidates")
@click.argument("counts_csv", type=click.Path(exists=True, dir_okay=False))
@click.option("--treated-histories", required=True, type=click.Path(exists=True, dir_okay=False),
              help="JSONL of the treated cohort's Dimensions publication records.")
@click.option("--treated", "treated_path", required=True, type=click.Path(exists=True, dir_okay=False),
              help="CSV of treated researcher IDs.")
@click.option("--treated-column", default="dimensions", show_default=True)
@click.option("--min-pubs", default=3, show_default=True, help="Pre-period publications needed to be eligible.")
@click.option("--before-year", default=2022, show_default=True, help="Coauthorship counts only before this year.")
@click.option("--max-team", default=10, show_default=True, help="Ignore joint papers with more authors than this.")
@click.option("--filter", "row_filter", default=None,
              help="pandas query on COUNTS_CSV keeping only screened-in candidates, e.g. "
                   "'total_publications >= 3 and first_publication_year <= 2021'.")
@click.option("--out", "out_path", required=True, type=click.Path())
def control_candidates(counts_csv, treated_histories, treated_path, treated_column, min_pubs, before_year,
                       max_team, row_filter, out_path) -> None:
    """Label candidates (from a `researcher_counts` pull step) as control,
    coauthor (spillover arm) or ineligible."""
    import pandas as pd

    from greylit.control import build_candidates
    from greylit.panel import read_records

    t = pd.read_csv(treated_path, dtype=str)
    treated = {x for v in t[treated_column].dropna() for x in str(v).split("; ")}
    counts = pd.read_csv(counts_csv, dtype={"id": str})
    if row_filter:
        counts = counts.query(row_filter)
    out = build_candidates(counts, read_records([treated_histories]), treated, min_pubs=min_pubs,
                           before_year=before_year, max_team=max_team)
    out.to_csv(out_path, index=False)
    click.echo(out["arm"].value_counts().to_string())


@main.group()
def panel() -> None:
    """Author-year panel for trajectory metrics and models."""


@panel.command("build")
@click.argument("histories", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--arms", "arms_paths", multiple=True, required=True, type=click.Path(exists=True, dir_okay=False),
              help="CSV(s) of study researchers: `id` (or --id-column) and `arm`. Repeatable, "
                   "e.g. the candidates CSV and a treated CSV.")
@click.option("--treated", "treated_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="CSV of treated IDs (`dimensions` column); added with arm=treated.")
@click.option("--keep-arms", default="treated,control,coauthor", show_default=True,
              help="Arms to include in the panel.")
@click.option("--years", nargs=2, type=int, default=(2016, 2025), show_default=True)
@click.option("--pre", nargs=2, type=int, default=(2016, 2021), show_default=True,
              help="Pre-period for the matching covariates.")
@click.option("--max-team", default=50, show_default=True, help="Ignore papers with more authors for coauthor ties.")
@click.option("--min-pubs", default=3, show_default=True,
              help="Pre-period publications to count as an incumbent (same rule for every arm).")
@click.option("--affiliations", "affiliation_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="Extra Dimensions JSONL with full author lists (e.g. the venue papers), used only to find "
                   "each researcher's modal pre-period institution when the histories lack affiliations.")
@click.option("--profiles", "profiles_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="JSONL of Dimensions researcher profiles (career age). Repeatable.")
@click.option("--orgs", "orgs_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="JSONL of Dimensions organisations (pre-period institution type). Repeatable.")
@click.option("--identity", "identity_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="CSV of identity corrections (researcher_id, action = merge / exclude / flag, target, "
                   "reason): fold split IDs, drop conflated ones, flag e.g. trigger-event authors.")
@click.option("--ties", "ties_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="Checked funding ties (`greylit ties`): adds tie_stated / tie_any (high confidence) and "
                   "tie_any_incl_low per researcher-year, tie_*_pre and first_tie_year_* per researcher, "
                   "tied_stated / tied_any / tied_any_incl_low per paper.")
@click.option("--allow-unchecked", is_flag=True,
              help="Use funding ties that have not passed the check (exploratory builds only; recorded in the meta).")
@click.option("--stance", "stance_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="Final stance codes from `greylit stance merge` (adds n_aixbio_threat / n_aixbio_defence). "
                   "Refused unless the review checkpoint passed.")
@click.option("--allow-unreviewed", is_flag=True, default=False,
              help="Use stance codes that have not passed review (exploratory builds only; recorded in the meta).")
@click.option("--out", "out_dir", required=True, type=click.Path(file_okay=False))
def panel_build(histories, arms_paths, treated_path, keep_arms, years, pre, max_team, min_pubs, affiliation_paths,
                profiles_paths, orgs_paths, identity_path, ties_path, allow_unchecked, stance_path, allow_unreviewed,
                out_dir) -> None:
    """Build pubs, authorships, the researcher-year panel, FoR field counts
    and per-researcher pre-period covariates from Dimensions history JSONL
    files (.jsonl or .jsonl.gz)."""
    import pandas as pd

    from greylit.panel import (
        AI_TITLE_VERSION,
        add_profiles,
        apply_identity,
        apply_stance,
        build_fields,
        build_panel,
        build_pubs,
        career_status,
        read_identity,
        read_records,
        researcher_covariates,
        write_panel,
    )

    arms = []
    for pth in arms_paths:
        df = pd.read_csv(pth, dtype={"id": str})
        arms.append(df[["id", "arm"]])
    if treated_path:
        t = pd.read_csv(treated_path, dtype=str)
        ids = {x for v in t["dimensions"].dropna() for x in str(v).split("; ")}
        arms.append(pd.DataFrame({"id": sorted(ids), "arm": "treated"}))
    arms = pd.concat(arms).drop_duplicates("id", keep="last")
    arms = arms[arms.arm.isin(keep_arms.split(","))]
    stance_report = None
    if stance_path:  # check the review checkpoint before the (slow) build
        from greylit.stance import read_final

        stance_codes, stance_report = read_final(stance_path, allow_unreviewed=allow_unreviewed)
    ties_report = None
    if ties_path:
        from greylit.funding.ties import load_checked

        ties, ties_report = load_checked(ties_path, allow_unchecked=allow_unchecked)
    pubs, auth = build_pubs(read_records(histories))
    if stance_path:
        pubs = apply_stance(pubs, stance_codes)
    flags: dict = {}
    identity = read_identity(identity_path) if identity_path else None
    if identity is not None:
        auth, arms, flags = apply_identity(auth, arms, identity)
    ids = list(arms.id)
    pnl = build_panel(pubs, auth, ids, years=tuple(years), max_team=max_team)
    fields = build_fields(pubs, auth, ids)
    org_pubs, org_auth = pubs, auth
    if affiliation_paths:
        xp, xa = build_pubs(read_records(affiliation_paths))
        if identity is not None:
            xa = apply_identity(xa, arms, identity)[0]
        org_pubs = pd.concat([pubs[["pub_id", "year"]], xp[["pub_id", "year"]]]).drop_duplicates("pub_id")
        # Affiliation-bearing rows first: slim history records have none, and
        # the same paper often appears in both inputs.
        org_auth = (pd.concat([xa, auth]).sort_values("org_id", na_position="last", kind="stable")
                    .drop_duplicates(["pub_id", "researcher_id"]))
    cov = researcher_covariates(pnl, fields, pre=tuple(pre), pubs=org_pubs, authorships=org_auth)
    res = arms.rename(columns={"id": "researcher_id"}).merge(cov, on="researcher_id", how="left")
    if ties_path:
        from greylit.funding.ties import (
            TIE_TYPES,
            pubs_with_ties,
            tie_covariates,
            tie_panel,
        )

        if identity is not None:  # ties coded against a split ID count for the merged person
            m = identity[identity.action == "merge"]
            ties = ties.assign(researcher_id=ties.researcher_id.replace(dict(zip(m.researcher_id, m.target))))
        pnl = pnl.merge(tie_panel(ties, tuple(years)), on=["researcher_id", "year"], how="left")
        for c in ("tie_stated", "tie_any", "tie_any_incl_low"):
            pnl[c] = pnl[c].fillna(False).astype(bool)
        res = res.merge(tie_covariates(ties, tuple(years), tuple(pre)), on="researcher_id", how="left")
        for c in [f"tie_{t}_pre" for t in TIE_TYPES] + ["tie_any_pre", "tie_any_pre_incl_low"]:
            res[c] = res[c].fillna(False).astype(bool)
        pubs = pubs_with_ties(pubs, auth, ties, tuple(years))
    if profiles_paths or orgs_paths:
        res = add_profiles(res, read_records(profiles_paths), read_records(orgs_paths), ref_year=pre[1])
    res["career_status"] = career_status(res, min_pubs=min_pubs, pre_end=pre[1])
    for col, members in flags.items():
        res[col] = res.researcher_id.isin(members)
    pnl = pnl.merge(res[["researcher_id", "arm", "career_status"]], on="researcher_id")
    meta = {"histories": list(histories), "arms": dict(arms.arm.value_counts()), "years": list(years),
            "min_pubs": min_pubs, "ai_title_version": AI_TITLE_VERSION,
            "identity": ({"file": str(identity_path), **identity.action.value_counts().to_dict()}
                         if identity is not None else None),
            "ties": ({"file": str(ties_path), "status": ties_report["status"], "confirmed": ties_report["confirmed"],
                      "allow_unchecked": allow_unchecked} if ties_report else None),
            "stance": ({"file": str(stance_path), "status": stance_report.get("status"),
                        "kappa_auto_vs_human": stance_report.get("kappa_auto_vs_human"),
                        "allow_unreviewed": allow_unreviewed} if stance_report else None),
            "career_status": {f"{a}/{c}": int(n) for (a, c), n in res.groupby(["arm", "career_status"]).size().items()},
            "pre": list(pre), "max_team": max_team, "pubs": len(pubs),
            "pubs_with_for": int(pubs.has_for.sum()) if len(pubs) else 0}
    write_panel(out_dir, pubs, auth, pnl, fields, meta, researchers=res)
    if "org_pre" in res:  # input for the organisations pull (pull_profiles.yaml)
        orgs = sorted(res.org_pre.dropna().unique())
        (Path(out_dir) / "org_ids_pre.txt").write_text("\n".join(orgs) + "\n", encoding="utf-8")
    click.echo(f"{len(pubs)} publications, {len(res)} researchers")
    click.echo(res.groupby(["arm", "career_status"]).size().unstack(fill_value=0).to_string())
    if len(pubs) and not pubs.has_for.any():
        click.echo("Warning: no FoR codes (category_for) in these records; topic metrics will be empty.", err=True)
    silent = res[res.n_pubs_pre.fillna(0) == 0]
    if len(silent):
        click.echo(f"Note: {len(silent)} researchers have no pre-period publications in the histories.", err=True)


@main.group()
def match() -> None:
    """Matched comparison groups."""


@match.command("cem")
@click.argument("researchers_csv", type=click.Path(exists=True, dir_okay=False))
@click.option("--design", "design_path", required=True, type=click.Path(exists=True, dir_okay=False),
              help="YAML matching design (see docs/examples/matching.aixbio.yaml).")
@click.option("--out", "out_dir", required=True, type=click.Path(file_okay=False))
def match_cem(researchers_csv, design_path, out_dir) -> None:
    """Coarsened exact matching for each group in a design file. Writes,
    per group, the matched table (strata, CEM weights), k:1 pairs and a
    balance table, plus cohort.csv (all groups, long) and summary.json."""
    import json

    import pandas as pd
    import yaml

    from greylit.matching import run_design

    design = yaml.safe_load(Path(design_path).read_text(encoding="utf-8"))
    res = pd.read_csv(researchers_csv, dtype={"researcher_id": str})
    results = run_design(res, design)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cohort = []
    for name, r in results.items():
        r["matched"].to_csv(out / f"{name}_matched.csv", index=False)
        r["pairs"].to_csv(out / f"{name}_pairs.csv", index=False)
        r["balance"].to_csv(out / f"{name}_balance.csv", index=False)
        m = r["matched"]
        m = m[m.matched]
        cohort.append(pd.DataFrame({"group": name, "researcher_id": m.researcher_id,
                                    "role": m.treated.map({True: "treated", False: "control"}),
                                    "stratum": m.stratum, "cem_weight": m.cem_weight}))
        s = r["summary"]
        click.echo(f"{name:18s} {s['matched_treated']:4d}/{s['treated']:<4d} treated matched, "
                   f"{s['matched_controls']:6d} controls, {s['strata']:3d} strata, "
                   f"max |balance| {s['max_abs_balance_after']:.2f}")
    pd.concat(cohort).to_csv(out / "cohort.csv", index=False)
    (out / "summary.json").write_text(json.dumps({n: r["summary"] for n, r in results.items()} |
                                                 {"_design": design}, indent=2, default=str), encoding="utf-8")


@main.group()
def stance() -> None:
    """Stance coding of AI-biosecurity papers (threat / defence), with
    human review checkpoints. Order: candidates -> (abstract pull) -> code
    -> review-sheet -> [team codes the sheet] -> merge -> panel build --stance."""


@stance.command("candidates")
@click.argument("pubs_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False),
              help="CSV of papers to code; a .ids.txt of their Dimensions IDs is written next to it "
                   "for the abstract pull (ids_file).")
def stance_candidates(pubs_path, out_path) -> None:
    """Papers flagged as AI + biosecurity (any stance), from panel/pubs.parquet."""
    import pandas as pd

    from greylit.stance import candidates

    pubs = pd.read_parquet(pubs_path) if str(pubs_path).endswith(".parquet") else pd.read_csv(pubs_path)
    c = candidates(pubs)
    c.to_csv(out_path, index=False)
    Path(out_path).with_suffix(".ids.txt").write_text("\n".join(c.pub_id.astype(str)) + "\n", encoding="utf-8")
    click.echo(f"{len(c)} papers to code -> {out_path}")


def _with_abstracts(cands, abstracts_paths):
    import pandas as pd

    from greylit.panel import read_records

    ab = {r["id"]: r.get("abstract") for r in read_records(abstracts_paths) if r.get("id")}
    out = cands.assign(abstract=cands.pub_id.astype(str).map(ab))
    return out, int(out.abstract.notna().sum()) if len(out) else 0, pd


@stance.command("code")
@click.argument("candidates_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--abstracts", "abstracts_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="Dimensions JSONL with `abstract` for the candidates (the abstract pull).")
@click.option("--codebook", "codebook_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False),
              help="Automated codes CSV (appended to; rerun to resume).")
@click.option("--model", default=None, help="Model ID (default: greylit.stance.DEFAULT_MODEL).")
@click.option("--effort", default="medium", show_default=True, type=click.Choice(["low", "medium", "high"]))
@click.option("--limit", type=int, default=None, help="Code at most this many (a trial run).")
def stance_code(candidates_path, abstracts_paths, codebook_path, out_path, model, effort, limit) -> None:
    """Automated stance coding (needs Anthropic API credentials:
    `ant auth login`, or ANTHROPIC_API_KEY)."""
    import pandas as pd

    from greylit.stance import DEFAULT_MODEL, code_records, load_codebook

    cands = pd.read_csv(candidates_path, dtype={"pub_id": str})
    cands, n_ab, _ = _with_abstracts(cands, abstracts_paths) if abstracts_paths else (cands, 0, None)
    if limit:
        cands = cands.head(limit)
    click.echo(f"{len(cands)} papers, {n_ab} with abstracts")

    def progress(i, n, row):
        click.echo(f"  {i}/{n} {row['pub_id']}: {row['code']}", err=True)

    res = code_records(cands, load_codebook(codebook_path), out_path, model=model or DEFAULT_MODEL,
                       effort=effort, progress=progress)
    click.echo(res.code.value_counts().to_string())


@stance.command("review-sheet")
@click.argument("auto_path", type=click.Path(exists=True, dir_okay=False))
@click.argument("candidates_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--abstracts", "abstracts_paths", multiple=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--sample-frac", default=0.2, show_default=True)
@click.option("--min-per-code", default=10, show_default=True)
@click.option("--low-confidence", default=0.7, show_default=True)
@click.option("--double-frac", default=0.3, show_default=True, help="Share of rows for a second coder.")
@click.option("--seed", default=2021, show_default=True)
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False),
              help=".xlsx (one sheet, coder columns first) or .csv.")
def stance_review_sheet(auto_path, candidates_path, abstracts_paths, sample_frac, min_per_code, low_confidence,
                        double_frac, seed, out_path) -> None:
    """Checkpoint 1: the sheet the team codes by hand."""
    import pandas as pd

    from greylit.stance import review_sheet

    auto = pd.read_csv(auto_path, dtype={"pub_id": str})
    cands = pd.read_csv(candidates_path, dtype={"pub_id": str})
    if abstracts_paths:
        cands = _with_abstracts(cands, abstracts_paths)[0]
    sheet = review_sheet(auto, cands, sample_frac=sample_frac, min_per_code=min_per_code,
                         low_confidence=low_confidence, double_frac=double_frac, seed=seed)
    if str(out_path).endswith(".xlsx"):
        sheet.to_excel(out_path, index=False)
    else:
        sheet.to_csv(out_path, index=False)
    click.echo(f"{len(sheet)} papers to review ({int(sheet.double_code.sum())} double-coded) -> {out_path}")
    click.echo(sheet.review_reason.value_counts().to_string())


@stance.command("merge")
@click.argument("auto_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--reviews", "review_paths", multiple=True, required=True, type=click.Path(exists=True, dir_okay=False),
              help="Filled review sheet(s) and/or manual code files (pub_id, code, coder, notes). Repeatable.")
@click.option("--min-kappa", default=0.7, show_default=True)
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False))
def stance_merge(auto_path, review_paths, min_kappa, out_path) -> None:
    """Checkpoint 2: merge human codes over automated ones, report
    agreement, and mark the codes passed or needing review."""
    import pandas as pd

    from greylit.stance import merge_reviews, write_final

    auto = pd.read_csv(auto_path, dtype={"pub_id": str})
    reviews = [pd.read_excel(p, dtype={"pub_id": str}) if str(p).endswith(".xlsx")
               else pd.read_csv(p, dtype={"pub_id": str}) for p in review_paths]
    final, report = merge_reviews(auto, reviews, min_kappa=min_kappa)
    write_final(final, report, out_path)
    click.echo(f"status: {report['status']}; kappa auto vs human {report['kappa_auto_vs_human']} "
               f"(n={report['n_auto_vs_human']}), between coders {report['kappa_between_coders']} "
               f"(n={report['n_double_coded']})")
    for p in report["problems"]:
        click.echo(f"  - {p}", err=True)


@main.group()
def ties() -> None:
    """Hand-coded funding ties (stated / institutional / network), with a
    second-coder check before the panel uses them. Order: seed (or
    template) -> [team codes and checks] -> check -> panel build --ties."""


@ties.command("template")
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False), help=".csv or .xlsx")
def ties_template(out_path) -> None:
    """An empty ties file with the right columns."""
    from greylit.funding.ties import template

    df = template()
    df.to_excel(out_path, index=False) if str(out_path).endswith(".xlsx") else df.to_csv(out_path, index=False)
    click.echo(f"wrote {out_path}")


@ties.command("seed")
@click.argument("histories", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--arms", "arms_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="Restrict to researchers in these arms files (column `id`). Repeatable.")
@click.option("--identity", "identity_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="Identity corrections: merged IDs are rewritten to their target.")
@click.option("--out", "out_path", required=True, type=click.Path(dir_okay=False), help=".xlsx or .csv")
def ties_seed(histories, arms_paths, identity_path, out_path) -> None:
    """Propose `stated` ties from acknowledgement and funding text that
    names a known funder (greylit.funding.grants.FUNDERS). Every row still
    needs a coder and a checker."""
    import pandas as pd

    from greylit.funding.ties import seed_from_records
    from greylit.panel import read_identity, read_records

    ids = None
    if arms_paths:
        ids = set().union(*(set(pd.read_csv(p, dtype=str)["id"].dropna()) for p in arms_paths))
    df = seed_from_records(read_records(histories), researcher_ids=ids)
    if identity_path:
        m = read_identity(identity_path)
        m = m[m.action == "merge"]
        df["researcher_id"] = df.researcher_id.replace(dict(zip(m.researcher_id, m.target)))
    df.to_excel(out_path, index=False) if str(out_path).endswith(".xlsx") else df.to_csv(out_path, index=False)
    named = df.researcher_id != ""
    click.echo(f"{len(df)} proposed ties ({int(named.sum())} assigned to a researcher, "
               f"{int((~named).sum())} to assign) -> {out_path}")
    if len(df):
        click.echo(df.funder.value_counts().to_string())


@ties.command("check")
@click.argument("ties_path", type=click.Path(exists=True, dir_okay=False))
def ties_check(ties_path) -> None:
    """The checkpoint: validate the file and report what still needs
    checking. Writes <file>.checkpoint.json."""
    from greylit.funding.ties import check_ties, read_ties, write_checkpoint

    report = check_ties(read_ties(ties_path))
    cp = write_checkpoint(ties_path, report)
    click.echo(f"status: {report['status']}; {report['confirmed']} confirmed, {report['rejected']} rejected "
               f"of {report['rows']} rows; {report['researchers']} researchers -> {cp}")
    for p in report["problems"]:
        click.echo(f"  - {p}", err=True)
    if report["funders_not_in_registry"]:
        click.echo(f"  note: funders not in the registry (kept as typed): {report['funders_not_in_registry']}",
                   err=True)


@main.group()
def identity() -> None:
    """Audit Dimensions researcher IDs (split / conflated) and maintain the
    identity-corrections file used by `panel build --identity`. Order:
    audit -> [review proposals] -> accept -> panel build --identity."""


def _arms_table(arms_paths, treated_path):
    import pandas as pd

    arms = [pd.read_csv(p, dtype={"id": str})[["id", "arm"]] for p in arms_paths]
    if treated_path:
        t = pd.read_csv(treated_path, dtype=str)
        ids = {x for v in t["dimensions"].dropna() for x in str(v).split("; ")}
        arms.append(pd.DataFrame({"id": sorted(ids), "arm": "treated"}))
    if not arms:
        raise click.UsageError("give --arms and/or --treated")
    return pd.concat(arms).drop_duplicates("id", keep="last")


@identity.command("audit")
@click.argument("histories", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--arms", "arms_paths", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="CSV(s) of study researchers (`id`, `arm`), as for panel build. Repeatable.")
@click.option("--treated", "treated_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="CSV of treated IDs (`dimensions` column), as for panel build.")
@click.option("--keep-arms", default="treated,control,coauthor", show_default=True,
              help="Arms to audit, e.g. `control,coauthor` to audit only those.")
@click.option("--identity", "identity_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="Existing identity file: IDs already in it are not proposed again.")
@click.option("--researchers", "researchers_path", type=click.Path(exists=True, dir_okay=False), default=None,
              help="panel/researchers.csv: its n_pubs_pre picks merge targets and is compared with OpenAlex. "
                   "Without it the audit's own count of small-team pre-period papers is used.")
@click.option("--openalex", type=click.Choice(["none", "flagged", "all"]), default="flagged", show_default=True,
              help="OpenAlex check by ORCID: for IDs already flagged by another signal, for every ID "
                   "with an ORCID (slow for controls: ~8 per second), or not at all.")
@click.option("--cache", "cache_dir", type=click.Path(file_okay=False), default=None,
              help="OpenAlex response cache (default: OUT/.cache/openalex).")
@click.option("--mailto", default=None, help="Email for OpenAlex's polite pool (not sent unless given).")
@click.option("--include-weak", is_flag=True,
              help="Also propose exclusions resting on one soft signal (a name clash, or a fragmented "
                   "coauthor network, unconfirmed by OpenAlex). Many are false alarms.")
@click.option("--pre", type=int, nargs=2, default=(2016, 2021), show_default=True)
@click.option("--max-team", type=int, default=50, show_default=True)
@click.option("--out", "out_dir", required=True, type=click.Path(file_okay=False))
def identity_audit(histories, arms_paths, treated_path, keep_arms, identity_path, researchers_path, openalex,
                   include_weak, cache_dir, mailto, pre, max_team, out_dir) -> None:
    """Propose identity corrections: `merge` for IDs that look like one
    person split, `exclude` for IDs that look like several people. Writes
    OUT/diagnostics.csv (every audited ID), OUT/proposals.xlsx (to review)
    and OUT/audit_meta.json."""
    import datetime
    import json

    import pandas as pd

    from greylit.identity.audit import (
        _openalex_fetch,
        collect,
        diagnostics,
        openalex_counts,
        propose,
    )
    from greylit.panel import read_identity, read_records

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    arms = _arms_table(arms_paths, treated_path)
    arms = arms[arms.arm.isin(keep_arms.split(","))]
    ids = set(arms.id)
    click.echo(f"auditing {len(ids)} researchers ...", err=True)
    info = collect(read_records(histories), ids, pre=tuple(pre), max_team=max_team)
    diag = diagnostics(info)
    diag.insert(1, "arm", diag.researcher_id.map(dict(zip(arms.id, arms.arm))))
    n_pubs = None
    if researchers_path:
        r = pd.read_csv(researchers_path, dtype={"researcher_id": str})
        n_pubs = dict(zip(r.researcher_id, r.n_pubs_pre.fillna(0).astype(int)))
    skip = set(read_identity(identity_path).researcher_id) if identity_path else set()
    arm_of = dict(zip(arms.id, arms.arm))
    oa = None
    if openalex != "none":
        if openalex == "flagged":  # anything with a conflation signal, weak ones included
            pre_flag = propose(info, diag, arms=arm_of, n_pubs=n_pubs, skip=skip, include_weak=True)
            check = set(pre_flag[pre_flag.action == "exclude"].researcher_id)
        else:
            check = set(diag.researcher_id)
        orcids = [str(o).split(";")[0] for rid, o in zip(diag.researcher_id, diag.orcids) if rid in check and o]
        click.echo(f"OpenAlex check for {len(orcids)} ORCIDs ...", err=True)
        oa = openalex_counts(orcids, pre=tuple(pre), cache_dir=cache_dir or out / ".cache" / "openalex",
                             fetch=_openalex_fetch(mailto))
        c = diag.orcids.str.split(";").str[0].map(lambda o: oa.get(o, {}) if o else {})
        diag["oa_name"] = c.map(lambda x: x.get("oa_name"))
        diag["oa_pre"] = c.map(lambda x: x.get("oa_pre"))
    props = propose(info, diag, arms=arm_of, n_pubs=n_pubs, oa=oa, skip=skip, include_weak=include_weak)
    diag.to_csv(out / "diagnostics.csv", index=False)
    props.to_excel(out / "proposals.xlsx", index=False)
    meta = {"histories": list(histories), "audited": len(info), "arms": arms.arm.value_counts().to_dict(),
            "pre": list(pre), "openalex": openalex, "skipped_existing": len(skip & set(diag.researcher_id)),
            "proposals": props.groupby(["action", "strength"]).size().rename("n").reset_index()
            .to_dict("records") if len(props) else [],
            "run_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    (out / "audit_meta.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    missing = len(ids) - len(info)
    click.echo(f"{len(info)} researchers audited ({missing} with no records in these histories); "
               f"{len(props)} proposals -> {out / 'proposals.xlsx'}")
    if len(props):
        click.echo(props.groupby(["arm", "action", "strength"]).size().to_string())


@identity.command("accept")
@click.argument("proposals_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--identity", "identity_path", required=True, type=click.Path(dir_okay=False),
              help="Identity file to add accepted rows to (created if missing).")
def identity_accept(proposals_path, identity_path) -> None:
    """Add proposals marked `accept` (with a reviewer) to the identity file.
    Rows already in it are not added twice; blank decisions stay pending."""
    import pandas as pd

    from greylit.identity.audit import accept
    from greylit.panel import read_identity

    props = (pd.read_excel(proposals_path, dtype=str) if str(proposals_path).endswith(".xlsx")
             else pd.read_csv(proposals_path, dtype=str))
    cur = pd.read_csv(identity_path, dtype=str) if Path(identity_path).exists() else None
    new, rep = accept(props, cur)
    tmp = Path(identity_path).with_suffix(".tmp.csv")
    new.to_csv(tmp, index=False)
    read_identity(tmp)  # validate before replacing
    tmp.replace(identity_path)
    click.echo(f"{rep['added']} rows added to {identity_path} ({rep['already_present']} already there); "
               f"{rep['rejected']} rejected, {rep['pending']} still pending.")
