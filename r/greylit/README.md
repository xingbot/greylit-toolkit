# greylit (R package)

Builds `igraph` citation and cocitation networks from the vertex/edge tables
that the Python package's `greylit export-network` command writes. This is
the R side of `greylit-toolkit`, designed as a direct answer to two specific
limits of `bibliometrix` for this project's use case:

1. **`bibliometrix` assumes a single indexed source** (Web of Science,
   Scopus, Dimensions, ...) with that source's own export shape. A
   purpose-built corpus — PubMed exports, Dimensions exports, and
   hand-extracted grey-literature citations merged together, as
   `greylit.network.build_corpus_tables` does on the Python side — has no
   single shape for `bibliometrix` to read. This package instead reads a
   generic two-table (vertices, edges) interchange format that any source
   can be mapped into once, upstream, in Python.
2. **`bibliometrix` doesn't stay fast outside that path.** Its cocitation
   and coupling matrices are commonly built with R-level loops/`apply` over
   all document or reference pairs, which is fine at a few hundred documents
   and thousands of references but becomes the bottleneck well before "tens
   of thousands of documents, millions of references." Every network
   operation in this package is a vectorized `data.table` join/aggregate
   (see `build_cocitation_graph`'s self-join), and large corpora are read
   from Parquet rather than CSV — both chosen specifically for that target
   scale, not just for small-corpus convenience.

## Install

```r
install.packages(c("igraph", "data.table"))
install.packages("arrow")  # optional, but required to read large (Parquet) exports
install.packages("r/greylit", repos = NULL, type = "source")  # from a clone of greylit-toolkit
```

`arrow` is a `Suggests` dependency, not a hard one: a corpus small enough
that the Python export also wrote a `.csv` copy (see `csv_threshold` in
`greylit.export.write_network_tables`) can be read and analyzed with only
`igraph` and `data.table` installed.

## Use

```r
library(greylit)

tables <- read_greylit_tables("network/")    # documents.{parquet,csv} + citation_edges.{parquet,csv}

g  <- build_citation_graph(tables$edges, tables$vertices)      # directed: source --cites--> cited
cg <- build_cocitation_graph(tables$edges, tables$vertices)     # undirected, weighted
top <- most_cited(tables$edges, tables$vertices, top_n = 25)

# From here on it's standard igraph — e.g.:
igraph::write_graph(g, "citations.graphml", format = "graphml")
igraph::degree(cg) |> sort(decreasing = TRUE) |> head()
```

## What this does *not* do (yet)

- **Fuzzy title matching.** Cross-resolution between a `Publication` and a
  `Citation` pointing at the same work (done on the Python side, in
  `greylit.network.build_corpus_tables`) is exact-key only: DOI, PMID,
  Dimensions ID, a caller-supplied external ID, or an exact normalized
  title. Two records for the same work with differently-punctuated titles
  and no shared ID will not collapse to one node. This is a known,
  documented limitation (see the main repo's `CONTRIBUTING.md`), not a
  silent approximation.
- **Bibliographic-coupling networks, co-authorship networks, and the rest of
  `bibliometrix`'s analysis surface.** This package covers citation and
  cocitation networks only — the two network types this project's own
  analysis needs first. Coupling/co-authorship on these same tables would
  follow the same vectorized-join pattern as `build_cocitation_graph` and is
  a natural extension, not a design change.

## Testing

```r
devtools::test()
```

Tests exercise `build_citation_graph` / `build_cocitation_graph` / `most_cited`
against small inline tables (no corpus needed), plus `read_greylit_tables`
against the CSV path. The Parquet read path depends on `arrow`; where it
isn't installed, `read_greylit_tables`'s own `arrow`-missing error path is
tested instead of silently skipping coverage.
