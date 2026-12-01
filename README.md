# greylit-toolkit

Extract citation/reference data from **grey literature** — think-tank
reports, NGO publications, government and IGO policy documents — that lack a
machine-readable bibliography, and fold the result into a generalized
literature-mapping pipeline alongside indexed sources like PubMed,
Dimensions, and Scopus.

Built out of a real research need: citation extraction is routinely the most
labor-intensive part of mapping a literature across a nascent policy area,
because the documents that matter most for understanding a fast-moving
debate (think-tank reports, government notices, NGO analyses) are exactly
the ones with no structured reference export. This package generalizes a
method validated by hand across dozens of real documents (see
[`docs/METHOD.md`](docs/METHOD.md)) into something scriptable and reusable.

## What's in here

- **`greylit.extract`** — fetch a document (HTML or PDF, local or remote),
  detect which of six citation-structure regimes it uses, and extract a
  complete, structured citation list via an LLM — using a specific prompt
  framing that reliably avoids the truncation ("here are 3 representative
  examples...") that a naive "quote me the references" request triggers.
- **`.claude/skills/extract-citations`** — the same method, packaged as a
  Claude Code skill, for researchers who want extraction done conversationally
  inside a Claude Code session (driving its own WebFetch tool) rather than as
  a standalone script.
- **`greylit.ingest`** — adapters that bring PubMed exports, Dimensions
  exports, Scopus exports (including per-document cited-reference lists —
  see `load_scopus_export`), and this package's own extraction output into
  one shared schema.
- **`greylit.corpus`** — one canonical document table (stable IDs, lists of
  authors/affiliations/funders, study-specific flags, document type) built
  from any mix of Scopus, Dimensions, PubMed, extraction-log and tracker
  exports, with a provenance table recording which source holds which
  document. Driven by a YAML config: `greylit corpus build corpus.yaml`.
- **`greylit.identity`** — author identity resolution on top of the corpus:
  ORCID / OpenAlex / Scopus / Dimensions IDs per authorship, persons joined
  by durable IDs rather than name strings: `greylit corpus authors corpus/`.
- **`greylit.funding`** — grants -> organizations -> people, with dates and
  amounts, and a pre-registrable funded-network roster:
  `greylit funding build`.
- **`greylit.events`** — candidate shock dates as versioned YAML, linked to
  the funded-network roster, with analysis windows: `greylit events build`.
- **`greylit.dimensions`** — Dimensions Analytics API client and
  config-driven pulls (corpus enrichment, author histories, control
  populations): `greylit dimensions pull`.
- **`greylit.entities`** — fuzzy entity resolution for author/organization
  name variants, producing resolved `people`/`orgs` roll-ups.
- **`greylit.network`** — citation and cocitation graph construction
  (networkx), with GraphML export for Gephi/Cytoscape, plus
  `build_corpus_tables` for the Parquet/CSV vertex-edge export below.
- **`greylit.cli`** — a `greylit` command for extraction and corpus merging
  without writing any code.
- **[`r/greylit`](r/greylit)** — an R package that builds `igraph` citation,
  cocitation, bibliographic-coupling, and co-authorship networks from this
  package's Parquet/CSV export, with community detection, pruning, styling,
  repelled labels, and styled Gephi export, without
  assuming the corpus came from a single indexed source the way
  `bibliometrix` does, and without the R-side performance ceiling that
  brings at real scale. See [`r/greylit/README.md`](r/greylit/README.md).

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the module layout and
the reasoning behind a few of the design choices.

## Install

```bash
pip install -e .
export ANTHROPIC_API_KEY=sk-ant-...   # only needed for greylit.extract (the LLM-calling module)
```

## Quickstart: extract citations from one document

```bash
greylit extract "https://example.org/report.pdf" \
  --title "Example Policy Report" \
  --source-type "Think Tank-NGO" \
  --out report_citations.xlsx
```

Or from Python:

```python
from greylit.extract import extract_citations

result = extract_citations(
    "https://example.org/report.pdf",
    doc_title="Example Policy Report",
    source_type="Think Tank-NGO",
)
print(result.log_entry.status, result.log_entry.citation_regime)
for c in result.citations:
    print(c.cited_authors, c.cited_year, c.cited_title)
```

## Batch extraction from a tracker

If you keep a literature tracker as a CSV (one row per document, with at
least `title` and `url` columns):

```bash
greylit extract-batch tracker.csv --out all_citations.xlsx
```

A document that fails (blocked, scanned PDF, network error) doesn't stop the
batch — it's logged with a status and a note, and extraction continues with
the next document.

## Building the canonical document table

```bash
greylit corpus build corpus.yaml
```

`corpus.yaml` lists the source exports, each with an adapter and a batch
label (see [`docs/examples/corpus.example.yaml`](docs/examples/corpus.example.yaml)).
The output directory gets `documents` (one row per distinct document),
`provenance` (one row per source record, with how it was matched) and
`versions` (preprint/published pairs). Rebuilding with `keep_ids_from`
pointing at the previous output keeps every document's ID.

### Completeness checks

```bash
greylit corpus check corpus/ --reference tracker --flag bsai_focus \
  --expect pubmed=journal --out corpus/reconciliation/
```

Reports, for each source: what share of the reference documents it holds
(by year and document type), which expected documents it is missing, and
which years look incomplete (a source's coverage dropping to zero or far
below its usual level, or the whole corpus dipping in a year relative to
its neighbours). Fuzzy and near-year title matches are listed for review.
`--fail-on-gaps` exits non-zero so the check can gate a pipeline. The same
checks run after every build when the corpus config has a `checks:` block.

### Author identities

```bash
greylit corpus authors corpus/
```

Resolves author name strings to durable person IDs. It uses the per-author
IDs a source provides (Scopus author IDs, Dimensions researcher IDs) and
looks each DOI up in OpenAlex for OpenAlex author IDs and ORCIDs (cached in
`corpus/.cache/openalex`; no contact details are sent unless you pass
`--mailto`). Authorships sharing any durable ID become one person.
Authorships with no ID are grouped by exact name only and never merged into
an ID-backed person; same-name pairs between the two are written to
`person_candidates.csv` for review. Outputs: `authorships.csv` (document x
author position, with IDs and `person_id`) and `persons.csv`. Person IDs
are kept across reruns.

### Funding-network linkage

```bash
greylit funding build --grants grants_export.csv --people people.csv --corpus corpus/ \
  --focus-area "Biosecurity & Pandemic Preparedness" --focus-area "Potential Risks from Advanced AI" \
  --out funding/
```

Links people to funders through their affiliations: grant recipients
(Open Philanthropy / Coefficient Giving export format; funder labels such
as OPP, Open Philanthropy and Coefficient Giving are normalized to one
funder) are matched strictly to affiliation strings, from a `people` sheet
and/or the dated institutions on P2 authorships. Writes `funding_links.csv`
(person x affiliation x grant), `funded_roster.csv` (per person:
`funded_since`, `funded_since_observed`, funders, recipients), document
funder acknowledgments, and `funding_params.json` (inputs' SHA-256 hashes,
parameters, timestamp) so the roster can be pre-registered before any
outcome is examined.

A link means "affiliated with an organization that received this grant",
not "paid by this grant". Grants to whole universities and similar bodies,
and matches to a parent organization, stay in the links but are left out
of the roster by default; `--institution-wide NAME` marks further broad
recipients. Set `--focus-area` for a study, or a global-health donation
counts as membership. `--as-of DATE` freezes the roster at a pre-event
cutoff.

### Event / trigger registry

```bash
greylit events build events.yaml --roster funding/funded_roster.csv --corpus corpus/ --out events/
```

Candidate shock dates live in a YAML file (see
[`docs/examples/events.example.yaml`](docs/examples/events.example.yaml)):
date and precision, tier (primary / secondary / placebo / reversal /
candidate), compound-window groups, verification status, host, people, and
document references whose authors are filled in from the corpus. For each
event the build reports how many of its people are on the funded-network
roster and how many were funded before the event
(`author_in_funded_network`; "unknown" when no people are listed), and
writes analysis windows with a publication-lag buffer. Undated, unverified
and duplicate events are excluded from windows and listed.

### Dimensions API

```bash
export DIMENSIONS_KEY=...            # or ~/.dimensions/dsl.ini, as dimcli uses
greylit dimensions pull dimensions.yaml
greylit dimensions check-researchers corpus/authorships.csv --out researcher_status.csv
```

A client for the Dimensions Analytics API (key -> two-hour token, refreshed
automatically; paced to the documented 30 requests per minute; retries;
paging that recovers records Dimensions drops for hyper-authorship; an
on-disk cache so interrupted pulls resume). Pulls are named queries in a
YAML file (see [`docs/examples/dimensions.example.yaml`](docs/examples/dimensions.example.yaml)):
DOIs (or a corpus's DOIs), researcher IDs (or a corpus's authorships), or a
raw DSL filter such as a set of venues for a control population. Each pull
writes JSONL plus the exact queries it ran; add the JSONL to a corpus with
`adapter: dimensions_api`, which keeps per-author researcher IDs and
ORCIDs, structured affiliations, funders, grant IDs and funding text, and
undoes Dimensions' padding of incomplete dates.

### Network tables for R

```bash
greylit corpus export-network corpus/ --funding funding/ --out network/
```

Writes `works`, `citation_edges` (from resolved reference lists, pointing at
corpus documents where possible), `authorships` (document x person ID),
`persons` (with funded-network roster columns when `--funding` is given) and
`versions`, all keyed on stable IDs. In R:

```r
x  <- read_greylit_corpus("network/")
e  <- collapse_versions(x$edges, x$versions)            # preprint + published = one work
g  <- build_coauthor_graph_ids(x$authorships, x$persons, years = c(2016, 2022))
st <- pair_state(x$authorships$doc_id, x$authorships$person_id)   # incremental counts
st <- pair_state_add(st, new$doc_id, new$person_id)               # add documents later
sp <- structural_position(x$authorships, x$persons,
                          windows = data.frame(window = c("pre", "post"), start = c(2016, 2023), end = c(2022, 2025)))
sp$summary   # roster vs others: mean centrality percentile, difference, permutation p
```

## Merging into a corpus

```bash
greylit merge \
  --pubmed pubmed_export.csv \
  --dimensions dimensions_export.xlsx \
  --scopus scopus_export.csv \
  --greylit all_citations.xlsx \
  --out corpus.xlsx \
  --graph cocitation.graphml
```

A Scopus export's own "References" column (one semicolon-joined
"authors, title, DOI" string per cited work) is parsed into individual
`Citation` records the same as any other source — see
`greylit.ingest.load_scopus_export` for exactly what is and isn't split out
of each reference string, and why.

This produces one workbook with resolved `publications`, `people`, `orgs`,
and `citations` sheets, plus (optionally) a cocitation GraphML file you can
open in Gephi.

## Bibliometric network analysis in R

```bash
pip install -e ".[parquet]"
greylit export-network --pubmed pubmed_export.csv --dimensions dimensions_export.xlsx \
  --scopus scopus_export.csv --greylit all_citations.xlsx --out-dir network/
```

This resolves citations against the corpus's own publications wherever
possible (shared DOI/PMID/title) so an internal citation collapses onto one
graph node instead of duplicating it — `bibliometrix` doesn't do this for a
non-Dimensions corpus — and writes `network/documents.parquet` +
`network/citation_edges.parquet` (plus `.csv` copies for small corpora).
Then, in R:

```r
# install.packages(c("igraph", "data.table", "arrow"))  # once
# install.packages("r/greylit", repos = NULL, type = "source")  # from this repo
library(greylit)

tables <- read_greylit_tables("network/")
g <- build_citation_graph(tables$edges, tables$vertices)
cocitation <- build_cocitation_graph(tables$edges, tables$vertices)
most_cited(tables$edges, tables$vertices, top_n = 25)
```

See [`r/greylit/README.md`](r/greylit/README.md) for why this is a
Parquet/`data.table`-based pipeline rather than a `bibliometrix` wrapper.

## Using this inside Claude Code instead

If you're already working in a Claude Code session, you don't need the
Python package or an API key at all — copy `.claude/skills/extract-citations`
into your own project's `.claude/skills/` directory (or point Claude Code at
this repo) and ask it to extract citations from a document or a tracker of
documents. It drives Claude Code's own WebFetch tool using the same method
and the same output schema, so results from either path merge cleanly.

## A note on scope and confidence

This is a research tool, not a bibliometrics product: the entity resolution
is a fast fuzzy-match first pass (see `docs/ARCHITECTURE.md`), and LLM-driven
extraction — however carefully prompted — can still miss or misread an entry,
especially from low-structure sources (inline-link-only citations carry only
a URL and anchor text, not full metadata). Every extraction is logged with a
`confidence` level and a citation regime, specifically so you can triage
which entries deserve a manual check before you rely on them. Treat this as
a tool that gets you most of the way there fast, not as a substitute for
spot-checking a sample before publication.

## License

MIT — see [`LICENSE`](LICENSE).
