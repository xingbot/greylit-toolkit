# Contributing

Issues and PRs welcome, especially:

- **New publisher patterns** for `greylit/extract/publishers.py` — if you've
  confirmed a reliable PDF URL pattern or landing-page quirk for a platform
  not yet covered (RAND and arXiv are the only ones hardcoded today), a PR
  with the pattern plus a one-line note on how you confirmed it is the most
  useful possible contribution.
- **New `greylit.ingest` adapters** for other literature databases (Scopus,
  Web of Science, institutional repositories). See `ingest/generic.py` for
  the column-mapping pattern most new sources can reuse without a bespoke
  module.
- **Regime edge cases** — if you find a document whose citation structure
  doesn't fit cleanly into the six regimes in `docs/METHOD.md`, open an
  issue with the document (or a description of its structure); regime
  coverage is based on real documents encountered, not a theoretical
  taxonomy, so it's expected to need extending.

## Running tests

```bash
pip install -e ".[dev]"
pytest
```

Tests use small synthetic fixtures (`tests/fixtures/`), not real documents —
please keep it that way in any PR; this avoids both copyright questions
around redistributing excerpts of real reports and the risk of a fixture
silently going stale when a real document's web page changes.

## Code style

`ruff check .` — no enforced formatter opinions beyond what ruff's default
rule set catches.
