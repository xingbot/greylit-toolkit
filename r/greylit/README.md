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
install.packages(c("ggraph", "ggrepel"))  # optional, for plot_network()'s repelled labels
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

### Networks

| Function | Nodes | Edge weight |
|---|---|---|
| `build_citation_graph()` | all works | directed, one edge per citation |
| `build_cocitation_graph()` | cited works | # documents citing both |
| `build_author_cocitation_graph()` | cited authors | # documents citing work by both |
| `build_coupling_graph()` | citing documents | # references shared |
| `build_coauthor_graph()` | authors | # documents co-authored |

The three undirected builders share one pair-counting core (a `data.table`
non-equi self-join on integer-coded keys) and the same scale controls:

- `min_weight`: drop weak ties.
- `normalize = "salton"` / `"jaccard"`: adds an edge `strength` that
  corrects for overall popularity.
- `min_citations` and `max_refs_per_doc` (cocitation), `max_citing_per_ref`
  (coupling), `max_authors_per_doc` and `min_docs` (co-authorship): filters
  applied *before* pairing, which is where the time and memory go.

Timings on a synthetic corpus of 20,000 documents / 800,000 references
(single core): cocitation over every cited work, 12 s (10.9M edges); with
`min_citations = 20`, 1.5 s; bibliographic coupling, 3 s.

### Cocitation analysis (documents and authors)

`cocitation_analysis()` runs the whole pipeline in one call: build, metrics
and communities on the full network, prune for display, style.

```r
docs    <- cocitation_analysis(tables$edges, tables$vertices, level = "documents")
authors <- cocitation_analysis(tables$edges, tables$vertices, level = "authors")

docs                     # summary: network size, thresholds used, clusters + top members
plot(authors)            # legend names each cluster after its most-cited members
docs$nodes               # every node: label, n_citations, community, degree, strength, pagerank, ...
docs$clusters            # one row per cluster: size, total citations, top members
docs$edges               # full edge list (weight, strength)
write_gephi_graphml(docs$graph, "doc_cocitation.graphml", layout = "fr")
```

- `level = "documents"`: cited works linked when one document cites both.
- `level = "authors"`: cited authors linked when one document cites work by
  both (`build_author_cocitation_graph()`). `author_scope = "first"`
  (default) counts each cited work under its first author, which holds up
  against "et al."-truncated reference lists; `"all"` uses every listed
  author. Spellings that differ only in case, periods, commas or spacing are
  merged (`merge_variants`), and `aliases` handles the rest. Cited works
  with no author text are left out, with a message giving the count; Scopus
  reference strings are the usual case.
- Defaults: `min_citations = 2`, `normalize = "salton"`. Communities are
  detected on the normalized strength, so clusters reflect specific
  association rather than shared popularity, and `plot()` lays out by it.
- Scale safety: above `max_nodes` (20,000) cited items, `min_citations` is
  raised; above `max_edges` (1M) edges, `min_weight` is raised. Each change
  is reported in a message and recorded in `$params`. On the 20,000-document
  / 800,000-reference synthetic corpus: documents 18 s, authors 30 s,
  end to end.

### Cocitation over time

```r
trend <- cocitation_over_time(tables$edges, tables$vertices, level = "documents", window = 5)
trend                               # per-window sizes, event counts, longest-lived lineages
plot(trend)                         # flow diagram: clusters per window, ribbons = shared nodes
plot(trend, type = "panels")        # one network per window on a shared layout
trend$transitions                   # matched cluster pairs: continue / split / merge
trend$lineages                      # each research front's lifespan, peak size, top members
write_gephi_graphml(period_graph(trend, "2015–2019"), "cocitation_2015_2019.graphml")
```

- Windows use the **citing** document's year (from `vertices$year`), since
  that is when a cocitation happens. Citing documents with no year are left
  out, with a message giving the count. Use `window`/`step` (with
  `step < window` for sliding windows), explicit `breaks`, or
  `cumulative = TRUE`.
- Each window runs the same pipeline as `cocitation_analysis()`, with the
  scale-safety thresholds applied per window and recorded in `$periods`.
  Labels are computed once across all windows, so a work keeps the same
  label throughout.
- Clusters in consecutive windows are matched by Jaccard similarity over
  the nodes present in both windows (reported as `similarity` in
  `$transitions`), so a front that keeps its core while
  gaining newly cited works still counts as continuing. Matches at
  `match_threshold` (0.3) or above are classified as continue / split /
  merge; unmatched clusters emerge or dissolve.
- Matches are chained into lineages, which keep one color across every
  plot. On a split the best-matching child continues the lineage; on a
  merge the best-matching parent's lineage continues.
- `level = "authors"` works the same way.

### Coupling and co-authorship over time

```r
fronts <- coupling_over_time(tables$edges, tables$vertices, window = 5)
teams  <- coauthorship_over_time(tables$vertices, window = 5)
plot(fronts)                        # same flow / panels plots as cocitation
fronts$clusters$top_references      # what each front builds on, per window
fronts$profiles                     # full reference profile per cluster and window
```

- Coupling nodes are citing documents, and each document belongs to one
  window, so with non-overlapping windows no node recurs. Clusters are
  matched across windows by **reference profile** instead: cosine
  similarity of how over-represented each reference is in the cluster
  compared with the whole window. A reference everyone cites has weight 0.
  Fronts and lineages are named after their most distinctive references.
- References cited by more than 10% of a window's documents (and by more
  than 50 documents) are left out of the coupling links
  (`max_citing_share`). They link nearly every pair, so they carry no
  front-specific signal and make the network quadratically dense. They
  still count in the profiles.
- Co-authorship matches clusters by shared authors, like cocitation.

### Guarding against artifact clusters (all three over-time analyses)

Community detection always returns clusters, even on data with no real
structure. Each window is therefore rebuilt once from shuffled data (who
cites what, or who writes with whom, reassigned at random with every count
kept), and its modularity is compared with the observed one. Windows whose
`modularity_excess` is below `min_modularity_excess` (0.1) keep their
clusters in the tables, but those clusters aren't tracked, and a message
names the windows. A fixed modularity cutoff can't do this: large sparse
random networks reach Q of 0.2 or more. On synthetic data, random citing
gives an excess near 0, and every random window is flagged across all three
analyses at 800,000 references; planted fronts give +0.27 to +0.45.
`null_model = FALSE` skips the shuffle (about half the run time).

Timings at 20,000 documents / 800,000 references, five windows, null model
on: cocitation 32 s, coupling 48 s, co-authorship 3 s.

### Metrics, pruning, styling, plotting

```r
cg <- build_cocitation_graph(tables$edges, tables$vertices,
                             min_citations = 5, normalize = "salton")
cg <- add_metrics(cg)                         # degree, strength, pagerank, community
cg <- prune_graph(cg, top_n = 200, by = "n_citations",
                  min_weight = 2, giant_component = TRUE)
cg <- style_graph(cg,
  color_by      = "community",                # or "kind", "year", "source_title", ...
  size_by       = "n_citations",
  label_top_n   = 30,                         # label only the 30 largest nodes
  edge_color_by = "source"
)

p <- plot_network(cg, legend_labels = c("1" = "Cluster A", "2" = "Cluster B"))
ggplot2::ggsave("cocitation.png", p, width = 10, height = 8, dpi = 300, bg = "white")

write_gephi_graphml(cg, "cocitation.graphml", layout = "fr")  # opens in Gephi already styled
```

- `add_metrics()` stores metrics as vertex attributes. Community ids are
  ranked by size (`1` = largest) and seeded, so colors are stable between
  runs. `betweenness` is opt-in because it is slow on large graphs.
- `prune_graph()` applies, in order: edge weight threshold, top-N vertices
  by a metric, minimum degree, largest component. Metrics computed before
  pruning are kept, so rankings reflect the full corpus.
- `style_graph()` writes igraph's standard plotting attributes (`color`,
  `size`, `label`, edge `color`/`width`), so one styling step serves
  `plot()`, `plot_network()`, and Gephi export.
  - Categorical attributes: Okabe–Ito (colorblind-safe), HCL "Dark 3" past
    8 groups. Only the `max_colors` largest groups get a color; the rest
    are grey "Other". Numeric attributes: viridis. `palette` takes a
    vector, a named vector (`c(corpus = "#0072B2", external = "#E69F00")`),
    or any `hcl.pals()` / `palette.pals()` name.
  - Labels default to "Surname Year" (`short_labels()`), disambiguated with
    a/b suffixes, falling back to a truncated title where there is no
    author. Only the `label_top_n` top-ranked nodes are labeled.
- `plot_network()` uses `ggraph` + `ggrepel` when installed: labels are
  pushed apart and off nodes, with leader lines and a white halo.
  `engine = "igraph"` needs no extra packages but uses base igraph label
  placement, which does not avoid overlaps; keep `label_top_n` small
  there. `layout_network()` picks Fruchterman–Reingold, or DrL above 3,000
  vertices.
- `write_gephi_graphml()` converts colors to the `r`/`g`/`b` attributes
  Gephi reads, keeps `size` and `label`, and optionally stores `x`/`y`.

### Author parsing

`split_authors()` and `author_table()` use the same delimiter rules as the
Python side's `greylit.entities.split_author_string`. Those rules expect
"Surname Initials, Surname Initials" (PubMed/Dimensions); for "Surname,
Given; Surname, Given" pass `sep = ";"`. Name variants are not merged here:
resolve them upstream with `greylit.entities`, or pass an `aliases` vector.

## What this does *not* do (yet)

- **Fuzzy title matching.** Cross-resolution between a `Publication` and a
  `Citation` pointing at the same work (done on the Python side, in
  `greylit.network.build_corpus_tables`) is exact-key only: DOI, PMID,
  Dimensions ID, a caller-supplied external ID, or an exact normalized
  title. Two records for the same work with differently-punctuated titles
  and no shared ID will not collapse to one node. This is a known,
  documented limitation (see the main repo's `CONTRIBUTING.md`), not a
  silent approximation.

## Testing

```r
devtools::test()
```

Tests exercise the graph builders (including a brute-force cross-check of
the pair counter on random data), metrics, pruning, styling, both plot
engines, and Gephi export against small inline tables (no corpus needed),
plus `read_greylit_tables` against the CSV path. The Parquet read path depends on `arrow`; where it
isn't installed, `read_greylit_tables`'s own `arrow`-missing error path is
tested instead of silently skipping coverage.

## Corpus networks (person- and document-keyed)

`read_greylit_corpus()` reads what `greylit corpus export-network` writes.
`collapse_versions()` merges preprints with their published versions in an
edge table. `build_coauthor_graph_ids()` builds co-authorship on resolved
person IDs, optionally for a year window. `pair_state()` /
`pair_state_add()` / `pair_state_graph()` keep co-occurrence counts
incrementally: weights are sums over documents, so new documents are added
without recounting, and adding the same document twice is refused. The
result is identical to a full rebuild. `structural_position()` computes
per-window centrality percentiles and compares a group (default: the
funded-network roster) with everyone else, with a permutation p-value: the
structural co-production test (B.4) when run on pre- and post-trigger
windows.
