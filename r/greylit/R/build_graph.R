#' Build a directed citation graph
#'
#' Thin wrapper around [igraph::graph_from_data_frame()] with the column
#' names `greylit-toolkit`'s Python side uses (`source_key`/`target_key` in
#' `edges`, `key` in `vertices`). Kept this close to the primitive on
#' purpose: at the scale this package targets, the cost is in `igraph`
#' itself, not in this wrapper, so there is nothing to optimize here beyond
#' not copying the data more than once.
#'
#' @param edges A `data.frame`/`data.table` with at least `source_key` and
#'   `target_key` columns (as read by [read_greylit_tables()]).
#' @param vertices Optional vertex attribute table with a `key` column
#'   matching `edges$source_key`/`edges$target_key`. Passing this gives
#'   every vertex its attributes (title, year, kind, ...) even if it has no
#'   edges; omitting it builds the graph from the edge list alone.
#'
#' @return An `igraph` directed graph: source document --cites--> cited work.
#' @export
build_citation_graph <- function(edges, vertices = NULL) {
  edges <- data.table::as.data.table(edges)
  data.table::setcolorder(edges, c("source_key", "target_key"))

  if (!is.null(vertices)) {
    vertices <- data.table::as.data.table(vertices)
    data.table::setcolorder(vertices, "key")
    igraph::graph_from_data_frame(edges, directed = TRUE, vertices = vertices)
  } else {
    igraph::graph_from_data_frame(edges, directed = TRUE)
  }
}

#' Build an undirected cocitation graph
#'
#' Two cited works are connected if some source document cites both; the
#' edge weight is how many source documents cite both. Built as a vectorized
#' non-equi self-join on integer-coded keys (via `data.table`) rather than a
#' nested loop over document pairs, which is the step that makes naive
#' cocitation code (including `bibliometrix`'s, on non-Dimensions input) slow
#' at scale: the join is O(pairs actually present), not O(n_docs^2), and
#' emits each unordered pair once rather than both orderings.
#'
#' @param edges A `data.frame`/`data.table` with `source_key` and
#'   `target_key` columns.
#' @param vertices Optional vertex attribute table (`key` column) to attach
#'   to the cocitation graph's nodes (which are the distinct `target_key`
#'   values, i.e. cited works).
#' @param min_weight Drop cocitation edges below this weight before building
#'   the graph (default `1`, i.e. keep everything). Raising this is the
#'   usual way to keep a dense cocitation graph tractable to lay out/plot at
#'   scale, without changing the underlying computation.
#' @param min_citations Only consider cited works cited by at least this many
#'   distinct source documents (default `1`). Filtering *before* the
#'   self-join is the single biggest lever on run time and memory for a large
#'   corpus: most cited works in a real corpus are cited once, and dropping
#'   them first removes most of the candidate pairs.
#' @param normalize `"none"` (default), `"salton"`, or `"jaccard"`. When not
#'   `"none"`, adds an edge attribute `strength` that corrects the raw
#'   `weight` for how often each work is cited overall, so two
#'   highly-cited classics don't dominate merely by being cited everywhere.
#' @param max_refs_per_doc Ignore source documents with more than this many
#'   references (default `Inf`). A single 1,000-reference review contributes
#'   ~500,000 pairs on its own.
#' @param keep_isolates Keep cited works (that pass `min_citations`) with no
#'   remaining cocitation edges as isolated vertices (default `FALSE`).
#'
#' @return An `igraph` undirected weighted graph among cited works. Each
#'   vertex carries `n_citations` (distinct citing documents) plus any
#'   `vertices` columns.
#' @export
build_cocitation_graph <- function(edges, vertices = NULL, min_weight = 1,
                                   min_citations = 1, normalize = "none",
                                   max_refs_per_doc = Inf,
                                   keep_isolates = FALSE) {
  dt <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])

  cited <- dt[, list(n = .N), by = list(key = target_key)]
  if (min_citations > 1) {
    dt <- dt[target_key %in% cited[n >= min_citations, key]]
  }

  pairs <- .pair_counts(dt$source_key, dt$target_key,
    min_weight = min_weight, normalize = normalize,
    max_group_size = max_refs_per_doc
  )
  kept <- attr(pairs, "item_counts")$key

  g <- .pairs_to_graph(pairs, if (keep_isolates) kept else NULL)
  if (igraph::vcount(g) > 0) {
    igraph::V(g)$n_citations <- cited$n[match(igraph::V(g)$name, cited$key)]
  }
  .attach_vertex_attrs(g, vertices)
}

#' Rank cited works by number of distinct citing documents
#'
#' @param edges A `data.frame`/`data.table` with `source_key` and
#'   `target_key` columns.
#' @param vertices Optional vertex table (`key`, `title`) to label results
#'   with a human-readable title instead of the raw key.
#' @param top_n How many rows to return (default `25`).
#'
#' @return A `data.table` with columns `key`, `title` (if `vertices` given),
#'   and `n_citing_docs`, sorted descending.
#' @export
most_cited <- function(edges, vertices = NULL, top_n = 25) {
  dt <- data.table::as.data.table(edges)[, list(source_key, target_key)]
  dt <- unique(dt)
  ranked <- dt[, list(n_citing_docs = .N), by = list(key = target_key)]
  data.table::setorder(ranked, -n_citing_docs)

  if (!is.null(vertices)) {
    vertices <- data.table::as.data.table(vertices)[, list(key, title)]
    ranked <- merge(ranked, vertices, by = "key", all.x = TRUE)
    data.table::setorder(ranked, -n_citing_docs)
  }

  utils::head(ranked, top_n)
}
