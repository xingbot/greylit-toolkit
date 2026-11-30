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
#' self-join on `source_key` (via `data.table`) rather than a nested loop
#' over document pairs, which is the step that makes naive cocitation code
#' (including `bibliometrix`'s, on non-Dimensions input) slow at scale: a
#' self-join is O(sum of pairs actually present), not O(n_docs^2).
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
#'
#' @return An `igraph` undirected weighted graph among cited works.
#' @export
build_cocitation_graph <- function(edges, vertices = NULL, min_weight = 1) {
  dt <- data.table::as.data.table(edges)[, list(source_key, target_key)]
  dt <- unique(dt)

  # Self-join each source's cited works against themselves to get every
  # co-cited pair, then count how many sources produced each pair. Column
  # names after a data.table self-join are source_key/target_key/i.target_key
  # (the join column is shared; the repeated non-join column gets an "i."
  # prefix) — renamed positionally here rather than relying on that exact
  # name, since it is a data.table implementation detail.
  pairs <- dt[dt, on = "source_key", allow.cartesian = TRUE]
  data.table::setnames(pairs, c("source_key", "a", "b"))
  pairs <- pairs[a < b]  # one row per unordered pair, not two

  cocitation <- pairs[, list(weight = .N), by = list(a, b)]
  cocitation <- cocitation[weight >= min_weight]

  g <- if (nrow(cocitation) == 0) {
    igraph::make_empty_graph(directed = FALSE)
  } else {
    igraph::graph_from_data_frame(cocitation, directed = FALSE)
  }

  if (!is.null(vertices) && igraph::vcount(g) > 0) {
    vertices <- data.table::as.data.table(vertices)
    node_keys <- igraph::V(g)$name
    attrs <- vertices[match(node_keys, vertices$key)]
    for (col in setdiff(names(attrs), "key")) {
      igraph::vertex_attr(g, col) <- attrs[[col]]
    }
  }

  g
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
