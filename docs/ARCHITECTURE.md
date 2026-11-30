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
      greylit_log.py  Round-trips greylit-toolkit's own extraction output.
      generic.py      Column-mapping-based loader for anything else
                       (Scopus, institutional repositories, ...).

  entities/      Fuzzy entity resolution for author/organization name
                 variants (rapidfuzz-based clustering), producing the
                 Person/Organization roll-ups.

  network/       Citation-graph and cocitation-graph construction
                 (networkx), plus simple "most cited" ranking and GraphML
                 export for Gephi/Cytoscape.

  export.py      Writes models back out to .xlsx — either the two-sheet
                 extraction format (extraction_log / grey_lit_citations) or
                 a broader multi-sheet corpus workbook (publications /
                 people / orgs / citations).

  cli.py         `greylit extract`, `greylit extract-batch`, `greylit merge`.

.claude/skills/extract-citations/
  SKILL.md       The Claude-Code-native path: drives WebFetch directly
                 instead of calling the Anthropic API, for researchers who
                 are already working in a Claude Code session and want
                 extraction done conversationally rather than as a
                 standalone script. Implements the same method as
                 extract/prompts.py and docs/METHOD.md.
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

**Why `greylit.ingest` doesn't try to cover every possible source format.**
PubMed and Dimensions are covered because their export shapes are stable and
common. Everything else goes through `greylit.ingest.generic`'s column-
mapping loader rather than a bespoke adapter — a mapping dict is cheaper to
write and maintain than a new module for every possible literature database,
and it's the pattern to follow if you want to add your own adapter for a
source this package doesn't know about yet (a thin wrapper around
`load_generic` is usually enough; see `ingest/generic.py`'s
`SCOPUS_EXAMPLE_MAPPING` for the shape).
