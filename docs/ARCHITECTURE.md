# Architecture

```
src/greylit/
  models/        Source-agnostic data model (Publication, Person,
                 Organization, Grant, Event, Citation, ExtractionLogEntry).
                 Every other module reads/writes these shapes, regardless of
                 where the data came from.

  extract/       Grey-literature citation extraction (the standalone,
                 non-Claude-Code path — calls the Anthropic API directly).
      prompts.py      The validated prompt templates (see docs/METHOD.md).
      fetch.py        URL/local-file fetching, PDF text-layer detection,
                       chunking for long documents.
      publishers.py   Known publisher URL patterns (RAND, arXiv) and the
                       GovAI-style href-extraction fallback.
      agent.py        Orchestration: fetch -> chunk -> call model -> parse
                       JSON -> Citation records, with pagination.

  ingest/        Adapters that map other sources into the shared model.
      pubmed.py       PubMed citation-manager exports.
      dimensions.py   Dimensions.ai exports (including resolved
                       "Cited references" when present).
      scopus.py       Scopus CSV exports, including parsing each document's
                       own "References" column into individual Citation
                       records (not just metadata) -- see its module
                       docstring for the single-quote-wrapped-field repair
                       this needed on a real export, and how a reference
                       entry's trailing DOI/URL/placeholder is told apart
                       from its (left un-split) authors+title text.
      greylit_log.py  Round-trips greylit-toolkit's own extraction output.
      generic.py      Column-mapping-based loader for anything else
                       (institutional repositories, Scopus metadata only
                       without its reference lists, ...).

  corpus/        The canonical document table (one row per distinct
                 document, from any number of source exports) with stable
                 doc_ids and a provenance table.
      model.py        Document (lists for authors/affiliations/funders,
                       generic named flags, every identifier) and
                       ProvenanceRecord.
      normalize.py    DOI/URL/title/date/name-list normalization and
                       doc-type classification (preprint servers detected
                       by DOI prefix and venue before trusting labels).
      adapters.py     Scopus, Dimensions, PubMed, extraction log, and a
                       column-mapped table adapter (Notion tracker defaults,
                       config-driven flags).
      merge.py        CorpusBuilder: matching (identifiers, then title+year,
                       then blocked fuzzy title; DOI-conflict veto),
                       priority-based field merging, stable IDs.
      versions.py     Preprint -> published-version links.
      reconcile.py    Standing completeness checks: coverage by source x
                       year x type against a reference set, per-source gap
                       lists, missing-year / coverage-drop / corpus-dip
                       detection, fuzzy-match review.
      io.py           documents / provenance / versions tables (Parquet +
                       CSV).
      config.py       `greylit corpus build CONFIG.yaml`.
      export_network.py  works / citation_edges / authorships / persons /
                       versions tables for the R package.

  identity/      Author identity resolution on top of corpus/.
      openalex.py     Batched, cached OpenAlex lookups by DOI (full author
                       lists for works the list endpoint truncates at 100).
      resolve.py      Authorships (doc x position) with source and OpenAlex
                       IDs; persons by union-find over ORCID / OpenAlex /
                       Scopus / Dimensions IDs; name-only fallback kept
                       separate; stable person IDs; id_conflict flag.

  funding/       Funding-network linkage on top of corpus/ and identity/.
      grants.py       Grants-export loader; funder normalization (OPP /
                       Open Philanthropy / Coefficient Giving -> one key).
      orgs.py         Strict affiliation -> recipient matching (exact,
                       alias, reordered, typo, parent; multi-org strings);
                       institution-wide detection.
      linkage.py      person <-> funder <-> date <-> amount links; roster
                       with funded_since; document funder acknowledgments;
                       pre-registration record.

  events.py      Event / trigger registry: YAML events (tiers, compound
                 groups, verification, same-as links, document refs),
                 roster linkage per event, pre/post analysis windows.

  dimensions/    Dimensions Analytics API.
      client.py       Auth (key -> JWT token, refresh), 30 req/min pacing,
                       retries, limit/skip paging with hyper-authorship
                       recovery, resumable page cache.
      pull.py         YAML-defined pulls (DOIs, researcher IDs, raw DSL);
                       researcher-ID obsolescence check.
      records.py      API records -> corpus Documents (researcher IDs,
                       ORCIDs, funders, grant IDs, de-padded dates);
                       `dimensions_api` corpus adapter.

  entities/      Fuzzy entity resolution for author/organization name
                 variants (rapidfuzz-based clustering), producing the
                 Person/Organization roll-ups.

  network/       Citation-graph and cocitation-graph construction
                 (networkx), plus simple "most cited" ranking and GraphML
                 export for Gephi/Cytoscape.
      citations.py    The networkx-based graph builders, and the shared
                       `cited_key`/`publication_key` identifier precedence
                       (DOI > PMID > Dimensions ID > external_id > title).
                       DOIs are case-folded before comparison: different
                       sources case them differently (e.g. a Scopus
                       reference-list DOI vs. a PubMed export's own), and an
                       uncased match would otherwise silently fail to
                       collapse the same work onto one vertex.
      build.py        `build_corpus_tables`: the Parquet/R-facing path.
                       Resolves a Citation's cited work against the corpus's
                       own Publications (via the same key precedence, plus
                       an exact-normalized-title fallback) so an internal
                       citation collapses onto one graph vertex instead of
                       duplicating it, then returns two plain DataFrames
                       (vertices, edges) rather than a networkx graph.

  export.py      Writes models back out to .xlsx — either the two-sheet
                 extraction format (extraction_log / grey_lit_citations) or
                 a broader multi-sheet corpus workbook (publications /
                 people / orgs / citations) — plus `write_network_tables`,
                 which writes `build_corpus_tables`'s two DataFrames as
                 Parquet (+ CSV for small corpora) for the R package below.

  cli.py         `greylit extract`, `greylit extract-batch`, `greylit merge`,
                 `greylit export-network`.

.claude/skills/extract-citations/
  SKILL.md       The Claude-Code-native path: drives WebFetch directly
                 instead of calling the Anthropic API, for researchers who
                 are already working in a Claude Code session and want
                 extraction done conversationally rather than as a
                 standalone script. Implements the same method as
                 extract/prompts.py and docs/METHOD.md.

r/greylit/       An R package (igraph + data.table) that reads
                 write_network_tables's Parquet/CSV output and builds
                 citation/cocitation igraph objects — see
                 r/greylit/README.md for why this exists instead of a
                 bibliometrix wrapper.
```

## Design choices worth knowing about

**Why pydantic for the models.** The schema is meant to be the shared
contract between independently-written adapters (ingest/*) and consumers
(entities/, network/, export.py) — pydantic validation catches a malformed
adapter early, at the point data enters the pipeline, rather than as a
confusing failure three modules downstream.

**Why the extraction agent asks for JSON rather than free text.** The
original version of this method (run manually inside a Claude Code
conversation) asked the model for a readable list and parsed it by eye. The
standalone package needs something a script can parse unattended, so
`greylit.extract.prompts` asks for a small JSON array per chunk instead —
same underlying "bibliographic metadata index" framing (see docs/METHOD.md
for why that framing matters), structured for machine parsing.

**Why entity resolution is fuzzy-match-based rather than using an external
identity service (ORCID, ROR).** Those registries are the right answer for
polished bibliometrics work, but they require network calls per entity and
often don't cover grey-literature authors (think-tank staff, government
officials) at all. `greylit.entities` is deliberately a fast, local, good-
enough first pass — cluster obvious spelling variants, let you review and
correct merges via `do_not_merge`, and leave registry-based resolution as a
follow-up step you can bolt on for the subset of entities that need it.

**Why `build_corpus_tables` returns DataFrames, not a networkx graph, and why
Parquet.** `build_citation_graph`/`build_cocitation_graph` in
`network/citations.py` already build networkx graphs, but networkx has no R
equivalent — handing R a graph object would mean round-tripping through
GraphML or pickling, both of which get slow and large well before "millions
of references." A flat vertex/edge table pair is both the natural
`igraph::graph_from_data_frame()` input and a format Python and R can each
read natively (pandas/pyarrow on one side, `arrow`/`data.table` on the
other). Parquet specifically, over CSV-always, is the direct answer to the
two things that make `bibliometrix` struggle on a large purpose-built
corpus: it's columnar and compressed (an order of magnitude smaller and
faster to load than CSV at the "millions of edges" scale this is meant to
reach), and it carries a schema (so e.g. `year` round-trips as an integer,
not a string to reparse). CSV is still written alongside it for corpora at
or below `write_network_tables`'s `csv_threshold`, since a small corpus is
easier to spot-check by eye in a format every tool can open without a
Parquet reader.

**Why `greylit.ingest` doesn't try to cover every possible source format.**
PubMed, Dimensions, and Scopus are covered because their export shapes are
stable and common (Scopus got a dedicated adapter rather than staying on the
generic column-mapping loader specifically because its "References" column —
a full cited-reference list per document — is worth parsing into real
`Citation` records, not just metadata; `generic.py`'s `SCOPUS_EXAMPLE_MAPPING`
still works for Scopus metadata alone if you don't need that). Everything
else goes through `greylit.ingest.generic`'s column-mapping loader rather
than a bespoke adapter — a mapping dict is cheaper to write and maintain
than a new module for every possible literature database, and it's the
pattern to follow if you want to add your own adapter for a source this
package doesn't know about yet (a thin wrapper around `load_generic` is
usually enough).

**Why a canonical document table with provenance, rather than per-source
sheets.** Parallel per-source sheets drift: a document present in one and
absent from another goes unnoticed until someone compares them by hand.
`greylit.corpus` merges every source into one table and keeps a provenance
row per (document, source record), so coverage of any source, year or
document type is a query rather than an audit. Document IDs are minted once
and reused on rebuild (`keep_ids_from`), so tables keyed on them (citations,
author panels, event links) survive re-ingestion and newly found DOIs.

**Why fields are merged by source priority rather than unioned.** Two
sources' author strings for the same paper ("Smith J" / "John Smith") would
double-count people if unioned, so each list comes whole from the
highest-priority source that has one. Flags are OR-ed (a document is
"focus" if any source says so); identifiers are unioned.

**Why author identity is ID-first, with names only as a fallback.**
`greylit.entities` clusters name strings by fuzzy similarity, which is fine
for a first pass over a few hundred documents but cannot tell two people
with one name apart, or one person with three spellings together, at the
scale of a field-wide study. `greylit.identity` joins authorships only
through durable identifiers (ORCID, OpenAlex, Scopus, Dimensions),
transitively, so an OpenAlex split person is rejoined by ORCID. Authorships
with no identifier stay separate, name-keyed persons; possible links to
ID-backed persons are listed for review, never applied automatically.

**Why organization matching is strict, and the roster conservative.** On
the AIxBio data, token-set fuzzy matching linked "University of
California" to "University of Southern California" and "Cognition" to a
rationality summer programme. A false organization match silently puts
people into a funding network, which is the very variable the
co-production test measures, so `greylit.funding` accepts only exact,
aliased, reordered and typo-level matches, and keeps institution-wide and
parent-organization links out of the roster unless asked for.
