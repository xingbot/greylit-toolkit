#' Cocitation analysis of documents or authors, end to end
#'
#' One call from the vertex/edge tables to an interpretable result: builds
#' the cocitation network at the chosen `level`, computes metrics and
#' communities on the *full* network, prunes to the `top_n` most-cited nodes
#' for display, styles it, and returns tidy node, edge, and cluster tables
#' alongside the graph. `plot()` the result for a labeled map whose legend
#' names each cluster after its most-cited members.
#'
#' - `level = "documents"`: nodes are cited works, linked when one source
#'   document cites both ([build_cocitation_graph()]).
#' - `level = "authors"`: nodes are cited authors, linked when one source
#'   document cites work by both ([build_author_cocitation_graph()]).
#'
#' Scale safety is on by default: if more than `max_nodes` cited items
#' would enter the pair computation, `min_citations` is raised to the
#' smallest value that brings it under `max_nodes`; if the network then has
#' more than `max_edges` edges, `min_weight` is raised the same way. Each
#' adjustment prints a message and is recorded in `params`. Set
#' `max_nodes = Inf, max_edges = Inf` to turn this off.
#'
#' @param edges,vertices Tables from [read_greylit_tables()]. `vertices` is
#'   required for `level = "authors"` and strongly recommended otherwise (it
#'   provides titles, years, and authors for labels).
#' @param level `"documents"` or `"authors"`.
#' @param author_scope For `level = "authors"`: `"first"` or `"all"`; see
#'   [build_author_cocitation_graph()].
#' @param min_citations Minimum distinct citing documents for a node to be
#'   included (before the scale-safety adjustment).
#' @param min_weight Minimum cocitation count for an edge.
#' @param normalize `"salton"` (default), `"jaccard"`, or `"none"`. When not
#'   `"none"`, the normalized `strength` drives community detection, so
#'   clusters reflect *specific* association rather than shared popularity.
#' @param max_refs_per_doc Ignore source documents citing more than this many
#'   works.
#' @param max_nodes Scale-safety cap on cited items entering the pair
#'   computation (default `20000`).
#' @param max_edges Scale-safety cap on cocitation edges (default `1e6`). If
#'   exceeded, `min_weight` is raised to the smallest value that fits and
#'   nodes left with no edges are dropped, with a message. Community
#'   detection is the step this protects: Louvain on ~4M edges takes close
#'   to a minute, on 1M a few seconds.
#' @param top_n Nodes kept in the returned display graph (ranked by
#'   `n_citations`). Node/edge/cluster tables always describe the full
#'   network.
#' @param community_method,resolution Passed to [add_metrics()].
#' @param label_top_n,color_by,palette,max_colors Passed to [style_graph()].
#' @param aliases,merge_variants,sep For `level = "authors"`; see
#'   [build_author_cocitation_graph()].
#' @param seed Seed for community detection.
#'
#' @return An object of class `greylit_cocitation`: a list with
#'   - `graph`: the pruned, styled `igraph` for plotting/export;
#'   - `nodes`: a `data.table` for every node in the full network (`key`,
#'     `label`, `n_citations`, `degree`, `strength`, `pagerank`,
#'     `community`, plus `title`/`year`/`authors` for documents or `n_works`
#'     for authors), sorted by `n_citations`;
#'   - `edges`: the full network's edges (`from`, `to`, `weight`, and
#'     `strength` if normalized);
#'   - `clusters`: one row per community (`community`, `n_nodes`,
#'     `total_citations`, `top_members`, `name`);
#'   - `params`: the settings actually used (including any adjusted
#'     `min_citations`).
#' @export
cocitation_analysis <- function(edges, vertices = NULL,
                                level = c("documents", "authors"),
                                author_scope = c("first", "all"),
                                min_citations = 2, min_weight = 1,
                                normalize = "salton",
                                max_refs_per_doc = Inf, max_nodes = 20000,
                                max_edges = 1e6,
                                top_n = 150,
                                community_method = c("louvain", "leiden", "walktrap"),
                                resolution = 1,
                                label_top_n = 30, color_by = "community",
                                palette = NULL, max_colors = 8,
                                aliases = NULL, merge_variants = TRUE, sep = NULL,
                                seed = 1) {
  level <- match.arg(level)
  author_scope <- match.arg(author_scope)
  community_method <- match.arg(community_method)
  if (level == "authors" && (is.null(vertices) || !all(c("key", "authors") %in% names(vertices)))) {
    stop("level = \"authors\" needs `vertices` with `key` and `authors` columns.", call. = FALSE)
  }

  net <- .cocitation_network(edges, vertices, level, author_scope, min_citations,
    min_weight, normalize, max_refs_per_doc, max_nodes, max_edges,
    community_method, resolution, aliases, merge_variants, sep, seed
  )
  g <- net$graph
  used_min <- net$min_citations
  used_min_weight <- net$min_weight

  labels <- .node_labels(g, level)
  igraph::V(g)$display_label <- labels

  nodes <- .node_table(g, level)
  edges_out <- data.table::as.data.table(igraph::as_data_frame(g, what = "edges"))
  clusters <- .cluster_table(nodes)

  # -- display graph ----------------------------------------------------------
  display <- prune_graph(g, top_n = top_n, by = "n_citations")
  display <- style_graph(display,
    color_by = color_by, palette = palette, max_colors = max_colors,
    size_by = "n_citations", label = "display_label",
    label_top_n = label_top_n, label_by_metric = "n_citations",
    edge_weight_attr = "weight", edge_color_by = "source"
  )

  structure(
    list(
      graph = display,
      nodes = nodes,
      edges = edges_out,
      clusters = clusters,
      params = list(
        level = level, author_scope = if (level == "authors") author_scope,
        min_citations = used_min, min_citations_requested = min_citations,
        min_weight = used_min_weight, min_weight_requested = min_weight,
        normalize = normalize,
        max_refs_per_doc = max_refs_per_doc, top_n = top_n,
        community_method = community_method, resolution = resolution,
        color_by = color_by
      )
    ),
    class = "greylit_cocitation"
  )
}

# Build the full cocitation network with metrics and communities, applying
# the scale-safety thresholds. Shared by cocitation_analysis() and
# cocitation_over_time().
.cocitation_network <- function(edges, vertices, level, author_scope,
                                min_citations, min_weight, normalize,
                                max_refs_per_doc, max_nodes, max_edges,
                                community_method, resolution, aliases,
                                merge_variants, sep, seed, quiet = FALSE) {
  e <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  if (is.finite(max_refs_per_doc)) {
    e <- e[, n := .N, by = source_key][n <= max_refs_per_doc][, n := NULL]
  }

  # -- scale safety: how many items would enter the pair step? -------------
  if (level == "authors") {
    cites <- .cited_authors(e, vertices, author_scope, 10, merge_variants, aliases, sep, quiet = quiet)
    item_cites <- cites[, list(n = data.table::uniqueN(source_key)), by = list(item = author)]$n
  } else {
    item_cites <- e[, list(n = .N), by = list(item = target_key)]$n
  }
  used_min <- .auto_min_citations(item_cites, min_citations, max_nodes)
  if (used_min > min_citations && !quiet) {
    message(sprintf(
      "Cocitation (%s): %s cited items at min_citations = %d exceeds max_nodes = %s; using min_citations = %d (%s items).",
      level, format(sum(item_cites >= min_citations), big.mark = ","), min_citations,
      format(max_nodes, big.mark = ","), used_min,
      format(sum(item_cites >= used_min), big.mark = ",")
    ))
  }

  # -- build ------------------------------------------------------------------
  g <- if (level == "documents") {
    build_cocitation_graph(e, vertices,
      min_weight = min_weight, min_citations = used_min, normalize = normalize
    )
  } else {
    .author_cocitation_from_cites(cites, min_weight, used_min, normalize, keep_isolates = FALSE)
  }

  capped <- .cap_edges(g, min_weight, max_edges, sprintf("Cocitation (%s)", level), quiet)
  g <- capped$graph
  used_min_weight <- capped$min_weight

  weight_attr <- if (normalize == "none") "weight" else "strength"
  g <- add_metrics(g,
    metrics = c("degree", "strength", "pagerank", "community"),
    community_method = community_method, resolution = resolution,
    weight_attr = weight_attr, seed = seed
  )

  list(graph = g, min_citations = used_min, min_weight = used_min_weight)
}

# If g has more than max_edges edges, raise the edge-weight threshold to the
# smallest value that fits and drop vertices left with no edges.
.cap_edges <- function(g, min_weight, max_edges, what, quiet = FALSE) {
  used <- as.integer(min_weight)
  if (igraph::ecount(g) > max_edges) {
    w <- igraph::edge_attr(g, "weight")
    used <- .auto_min_citations(w, min_weight, max_edges)
    n_before <- igraph::vcount(g)
    g <- igraph::delete_edges(g, which(w < used))
    g <- igraph::delete_vertices(g, which(igraph::degree(g) == 0))
    if (!quiet) message(sprintf(
      "%s: %s edges exceeds max_edges = %s; using min_weight = %d (%s edges; %s nodes left with no edges were dropped).",
      what, format(length(w), big.mark = ","), format(max_edges, big.mark = ","),
      used, format(igraph::ecount(g), big.mark = ","),
      format(n_before - igraph::vcount(g), big.mark = ",")
    ))
  }
  list(graph = g, min_weight = used)
}

# Smallest threshold >= requested that leaves at most max_nodes items.
.auto_min_citations <- function(counts, requested, max_nodes) {
  if (!is.finite(max_nodes) || sum(counts >= requested) <= max_nodes) {
    return(as.integer(requested))
  }
  sorted <- sort(counts, decreasing = TRUE)
  # threshold must exceed the count of the (max_nodes + 1)-th item
  as.integer(max(requested, sorted[max_nodes + 1] + 1))
}

.node_labels <- function(g, level) {
  if (igraph::vcount(g) == 0) {
    return(character(0))
  }
  if (level == "authors") {
    return(igraph::V(g)$name)
  }
  va <- igraph::vertex_attr_names(g)
  nv <- igraph::vcount(g)
  lab <- short_labels(
    if ("authors" %in% va) igraph::V(g)$authors else rep(NA, nv),
    if ("year" %in% va) igraph::V(g)$year else NULL,
    if ("title" %in% va) igraph::V(g)$title else NULL
  )
  ifelse(is.na(lab), igraph::V(g)$name, lab)
}

.node_table <- function(g, level) {
  v <- data.table::as.data.table(igraph::as_data_frame(g, what = "vertices"))
  if (nrow(v) == 0) {
    return(data.table::as.data.table(list(key = character(0), label = character(0),
                                  n_citations = integer(0), community = integer(0))))
  }
  data.table::setnames(v, c("name", "display_label"), c("key", "label"))
  front <- c("key", "label", "n_citations", "community", "degree", "strength", "pagerank")
  extra <- if (level == "documents") {
    intersect(c("title", "year", "authors", "source_title", "doi", "kind"), names(v))
  } else {
    intersect("n_works", names(v))
  }
  v <- v[, c(intersect(front, names(v)), extra), with = FALSE]
  data.table::setorder(v, -n_citations, key)
  v[]
}

.cluster_table <- function(nodes, n_top = 5) {
  if (nrow(nodes) == 0) {
    return(data.table::data.table(
      community = integer(0), n_nodes = integer(0),
      total_citations = integer(0), top_members = character(0), name = character(0)
    ))
  }
  cl <- nodes[order(-n_citations), list(
    n_nodes = .N,
    total_citations = sum(n_citations),
    top_members = paste(utils::head(label, n_top), collapse = "; "),
    name = paste(utils::head(label, 2), collapse = ", ")
  ), by = community]
  data.table::setorder(cl, community)
  cl[]
}

#' @export
print.greylit_cocitation <- function(x, ...) {
  p <- x$params
  cat(sprintf(
    "<greylit cocitation analysis: %s%s>\n", p$level,
    if (identical(p$level, "authors")) sprintf(" (%s author)", p$author_scope) else ""
  ))
  cat(sprintf(
    "  full network: %s nodes, %s edges (min_citations = %d%s, min_weight = %d%s, normalize = %s)\n",
    format(nrow(x$nodes), big.mark = ","), format(nrow(x$edges), big.mark = ","),
    p$min_citations,
    if (p$min_citations != p$min_citations_requested) sprintf(" [raised from %d]", p$min_citations_requested) else "",
    p$min_weight,
    if (p$min_weight != p$min_weight_requested) sprintf(" [raised from %d]", p$min_weight_requested) else "",
    p$normalize
  ))
  cat(sprintf(
    "  display graph: %s nodes (top %s by citations)\n",
    format(igraph::vcount(x$graph), big.mark = ","), format(p$top_n, big.mark = ",")
  ))
  cat(sprintf("  %d clusters (%s)\n", nrow(x$clusters), p$community_method))
  if (nrow(x$clusters) > 0) {
    show <- utils::head(x$clusters, 8)
    for (i in seq_len(nrow(show))) {
      cat(sprintf(
        "    %2d. %4d nodes  %s\n", show$community[i], show$n_nodes[i],
        truncate_label(show$top_members[i], 70)
      ))
    }
    if (nrow(x$clusters) > 8) cat(sprintf("    ... and %d more\n", nrow(x$clusters) - 8))
  }
  invisible(x)
}

#' Plot a cocitation analysis
#'
#' Calls [plot_network()] on the analysis's display graph. When colored by
#' community, legend entries are named after each cluster's two most-cited
#' members (override with `legend_labels`).
#'
#' @param x A `greylit_cocitation` object.
#' @param title Plot title (a sensible default is generated).
#' @param legend_labels Optional named vector, e.g. `c("1" = "Biosecurity")`.
#' @param layout A layout matrix or [layout_network()] method. Default: FR
#'   weighted by the normalized `strength` (if the analysis was normalized).
#' @param ... Passed to [plot_network()].
#' @export
plot.greylit_cocitation <- function(x, title = NULL, legend_labels = NULL,
                                    layout = NULL, ...) {
  if (is.null(legend_labels) && identical(x$params$color_by, "community") && nrow(x$clusters) > 0) {
    legend_labels <- stats::setNames(
      paste0(x$clusters$community, ": ", truncate_label(x$clusters$name, 34)),
      x$clusters$community
    )
  }
  title <- title %||% sprintf(
    "%s cocitation", if (x$params$level == "authors") "Author" else "Document"
  )
  if (is.null(layout)) {
    # Lay out by the popularity-corrected strength when available, so
    # clusters separate instead of every heavily-cited node piling into
    # the middle.
    wa <- if ("strength" %in% igraph::edge_attr_names(x$graph)) "strength" else "weight"
    layout <- layout_network(x$graph, weight_attr = wa)
  }
  plot_network(x$graph, layout = layout, title = title, legend_title = "Cluster",
               legend_labels = legend_labels, ...)
}
