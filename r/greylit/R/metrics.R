#' Add centrality and community attributes to a graph's vertices
#'
#' Computes the vertex measures most bibliometric maps are sized, colored,
#' or labeled by, and stores them as vertex attributes so [style_graph()] and
#' [prune_graph()] can refer to them by name.
#'
#' @param g An `igraph` graph from one of the `build_*_graph()` functions.
#' @param metrics Any of `"degree"`, `"in_degree"`, `"out_degree"`,
#'   `"strength"` (weighted degree), `"pagerank"`, `"betweenness"`,
#'   `"community"`. `in_degree`/`out_degree` only apply to directed graphs and
#'   `strength` only to weighted ones; requesting them otherwise is skipped
#'   silently. `betweenness` is not in the default set: it is
#'   O(V * E) and becomes the bottleneck past ~50k vertices; pass
#'   `betweenness_cutoff` to bound it.
#' @param community_method `"louvain"` (default; fast, fine to ~10^6 edges),
#'   `"leiden"` (better-connected communities, needs igraph >= 1.3), or
#'   `"walktrap"` (slower, sometimes cleaner on small graphs). Directed graphs
#'   are collapsed to undirected for community detection.
#' @param resolution Community resolution (Louvain/Leiden). Higher gives more,
#'   smaller communities.
#' @param weight_attr Edge attribute to use as weight where weights apply
#'   (default `"weight"` if present). Pass `"strength"` to use a normalized
#'   weight from `normalize = "salton"`/`"jaccard"`.
#' @param betweenness_cutoff Max path length for betweenness (`-1`, the
#'   default, means exact).
#' @param seed Random seed for community detection, so colors are
#'   reproducible run to run.
#'
#' @return `g`, with new vertex attributes named after each metric. Community
#'   ids are renumbered so `1` is the largest community, `2` the next, etc.
#' @export
add_metrics <- function(g,
                        metrics = c("degree", "in_degree", "strength", "pagerank", "community"),
                        community_method = c("louvain", "leiden", "walktrap"),
                        resolution = 1, weight_attr = "weight",
                        betweenness_cutoff = -1, seed = 1) {
  community_method <- match.arg(community_method)
  directed <- igraph::is_directed(g)
  w <- if (weight_attr %in% igraph::edge_attr_names(g)) {
    igraph::edge_attr(g, weight_attr)
  } else {
    NULL
  }

  if ("degree" %in% metrics) {
    igraph::V(g)$degree <- igraph::degree(g, mode = "all")
  }
  if ("in_degree" %in% metrics && directed) {
    igraph::V(g)$in_degree <- igraph::degree(g, mode = "in")
  }
  if ("out_degree" %in% metrics && directed) {
    igraph::V(g)$out_degree <- igraph::degree(g, mode = "out")
  }
  if ("strength" %in% metrics && !is.null(w)) {
    igraph::V(g)$strength <- igraph::strength(g, weights = w)
  }
  if ("pagerank" %in% metrics) {
    igraph::V(g)$pagerank <- igraph::page_rank(g, weights = w, directed = directed)$vector
  }
  if ("betweenness" %in% metrics) {
    # Betweenness treats weights as distances; a co-occurrence weight is a
    # similarity, so invert it.
    bw <- if (is.null(w)) NULL else 1 / w
    igraph::V(g)$betweenness <- igraph::betweenness(g,
      weights = bw, directed = directed, cutoff = betweenness_cutoff
    )
  }
  if ("community" %in% metrics) {
    igraph::V(g)$community <- detect_communities(g,
      method = community_method,
      resolution = resolution, weights = w, seed = seed
    )
  }
  g
}

#' Detect communities and return size-ranked integer ids
#'
#' @inheritParams add_metrics
#' @param method Community detection algorithm; see `community_method` in
#'   [add_metrics()].
#' @param weights Edge weights, or `NULL`.
#' @return An integer vector, one per vertex; `1` is the largest community.
#' @export
detect_communities <- function(g, method = c("louvain", "leiden", "walktrap"),
                               resolution = 1, weights = NULL, seed = 1) {
  method <- match.arg(method)
  if (igraph::vcount(g) == 0) {
    return(integer(0))
  }
  ug <- g
  if (igraph::is_directed(g)) {
    igraph::E(ug)$.w <- if (is.null(weights)) 1 else weights
    ug <- .as_undirected(ug, mode = "collapse", edge.attr.comb = list(.w = "sum", "ignore"))
    weights <- igraph::E(ug)$.w
  }

  if (!is.null(seed)) {
    old <- if (exists(".Random.seed", envir = globalenv())) get(".Random.seed", envir = globalenv()) else NULL
    on.exit(if (is.null(old)) rm(".Random.seed", envir = globalenv()) else assign(".Random.seed", old, envir = globalenv()))
    set.seed(seed)
  }

  memb <- if (igraph::ecount(ug) == 0) {
    seq_len(igraph::vcount(ug))
  } else {
    switch(method,
      louvain = igraph::membership(igraph::cluster_louvain(ug, weights = weights, resolution = resolution)),
      leiden = igraph::membership(igraph::cluster_leiden(ug,
        weights = weights,
        resolution_parameter = resolution, objective_function = "modularity", n_iterations = -1
      )),
      walktrap = igraph::membership(igraph::cluster_walktrap(ug, weights = weights))
    )
  }
  memb <- as.integer(memb)
  # Rank by size (ties broken by first appearance) so community 1 is always
  # the biggest; palettes then give the biggest groups the most distinct colors.
  sizes <- table(memb)
  order_ids <- as.integer(names(sizes))[order(-as.integer(sizes), match(as.integer(names(sizes)), memb))]
  match(memb, order_ids)
}

#' Reduce a graph to something that can be laid out and read
#'
#' A cocitation network over a real corpus easily has 10^5 vertices and 10^7
#' edges; no layout or plot is legible at that size. `prune_graph()` applies
#' the usual reductions in a fixed, documented order: edge weight threshold
#' -> top-N vertices by a metric -> minimum degree -> largest component.
#'
#' @param g An `igraph` graph.
#' @param top_n Keep only the `top_n` vertices ranked by `by` (default `NULL`,
#'   keep all).
#' @param by Vertex attribute or metric to rank by: any existing vertex
#'   attribute, or `"degree"`/`"strength"`/`"pagerank"` (computed on the fly
#'   if absent).
#' @param min_weight Drop edges whose `weight_attr` is below this.
#' @param weight_attr Edge attribute that `min_weight` applies to.
#' @param min_degree After the steps above, drop vertices with degree below
#'   this (default `0`).
#' @param giant_component Keep only the largest connected component (weak
#'   components for a directed graph). Default `FALSE`.
#'
#' @return The pruned graph. Vertex attributes (including any computed by
#'   [add_metrics()] on the *full* graph) are carried through unchanged, so
#'   rankings reflect the whole corpus, not the pruned subgraph.
#' @export
prune_graph <- function(g, top_n = NULL, by = "degree", min_weight = NULL,
                        weight_attr = "weight", min_degree = 0,
                        giant_component = FALSE) {
  if (!is.null(min_weight) && weight_attr %in% igraph::edge_attr_names(g)) {
    drop <- which(igraph::edge_attr(g, weight_attr) < min_weight)
    if (length(drop)) g <- igraph::delete_edges(g, drop)
  }

  if (!is.null(top_n) && igraph::vcount(g) > top_n) {
    score <- .vertex_score(g, by)
    keep <- order(score, decreasing = TRUE)[seq_len(top_n)]
    g <- igraph::induced_subgraph(g, sort(keep))
  }

  if (min_degree > 0) {
    drop <- which(igraph::degree(g) < min_degree)
    if (length(drop)) g <- igraph::delete_vertices(g, drop)
  }

  if (giant_component && igraph::vcount(g) > 0) {
    comp <- igraph::components(g, mode = "weak")
    g <- igraph::induced_subgraph(g, which(comp$membership == which.max(comp$csize)))
  }
  g
}

# Resolve `by` to a numeric score per vertex: an existing attribute wins,
# otherwise compute a known metric.
.vertex_score <- function(g, by) {
  if (by %in% igraph::vertex_attr_names(g)) {
    s <- igraph::vertex_attr(g, by)
    if (!is.numeric(s)) stop("Vertex attribute '", by, "' is not numeric.", call. = FALSE)
    s[is.na(s)] <- -Inf
    return(s)
  }
  w <- if ("weight" %in% igraph::edge_attr_names(g)) igraph::E(g)$weight else NULL
  switch(by,
    degree = igraph::degree(g, mode = "all"),
    in_degree = igraph::degree(g, mode = "in"),
    out_degree = igraph::degree(g, mode = "out"),
    strength = igraph::strength(g, weights = w),
    pagerank = igraph::page_rank(g, weights = w)$vector,
    stop("Unknown metric or vertex attribute: '", by, "'.", call. = FALSE)
  )
}

# igraph 2.1 renamed as.undirected() to as_undirected() and deprecated the
# old name; igraph < 2.1 only has the old one. Use whichever exists.
.as_undirected <- function(...) {
  ns <- asNamespace("igraph")
  f <- if (exists("as_undirected", envir = ns, inherits = FALSE)) {
    get("as_undirected", envir = ns)
  } else {
    get("as.undirected", envir = ns)
  }
  f(...)
}
