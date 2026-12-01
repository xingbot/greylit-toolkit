# Shared engine behind cocitation_over_time(), coupling_over_time(), and
# coauthorship_over_time(): build one network per time window, then match
# clusters across consecutive windows and chain the matches into lineages.
#
# What differs between the three is (a) which dated "units" a window
# selects (citing documents, or authored documents), (b) how a window's
# network is built, (c) which vertex attribute measures a node's size, and
# (d) how clusters are compared across windows: by shared nodes when nodes
# recur (cited works, authors), or by reference profiles when they don't
# (each citing document lives in exactly one window).

.network_over_time <- function(type, unit_years, unit_noun, build_window,
                               labels_fun, size_col, rank_col, match_on,
                               window, step, breaks, cumulative, year_range,
                               match_threshold, min_cluster_size, params,
                               min_modularity_excess = 0.1, null_model = TRUE,
                               seed = 1) {
  # -- place units in time ----------------------------------------------------
  n_units <- length(unit_years)
  n_no_year <- sum(is.na(unit_years))
  if (n_no_year > 0) {
    message(sprintf(
      "%s over time: %s of %s %s (%.0f%%) have no year and were left out.",
      .type_title(type), format(n_no_year, big.mark = ","),
      format(n_units, big.mark = ","), unit_noun, 100 * n_no_year / n_units
    ))
  }
  unit_years <- unit_years[!is.na(unit_years)]
  if (!is.null(year_range)) {
    unit_years <- unit_years[unit_years >= year_range[1] & unit_years <= year_range[2]]
  }
  if (length(unit_years) == 0) stop("No ", unit_noun, " with a year in range.", call. = FALSE)

  periods <- .make_periods(range(unit_years), window, step %||% window, breaks, cumulative)

  # -- one network per window -------------------------------------------------
  node_list <- edge_list <- prof_list <- vector("list", nrow(periods))
  periods[, `:=`(n_docs = 0L, n_nodes = 0L, n_edges = 0L, n_clusters = 0L,
                 modularity = NA_real_, modularity_null = NA_real_)]
  keep_cols <- unique(c("name", size_col, rank_col, "community", "degree", "strength", "pagerank"))
  for (p in seq_len(nrow(periods))) {
    keys <- names(unit_years)[unit_years >= periods$start[p] & unit_years <= periods$end[p]]
    data.table::set(periods, p, "n_docs", length(keys))
    if (length(keys) < 2) next
    res <- build_window(keys)
    if (is.null(res)) next
    for (nm in names(res$extras)) data.table::set(periods, p, nm, res$extras[[nm]])
    g <- res$graph
    if (igraph::vcount(g) == 0) next

    vt <- data.table::as.data.table(igraph::as_data_frame(g, what = "vertices"))
    vt <- vt[, intersect(keep_cols, names(vt)), with = FALSE]
    data.table::setnames(vt, "name", "key")
    vt[, period := p]
    node_list[[p]] <- vt

    et <- data.table::as.data.table(igraph::as_data_frame(g, what = "edges"))
    et[, period := p]
    edge_list[[p]] <- et

    if (!is.null(res$profile)) {
      pr <- res$profile(vt[, list(key, community)])
      pr[, period := p]
      prof_list[[p]] <- pr
    }
    data.table::set(periods, p, c("n_nodes", "n_edges", "n_clusters", "modularity"),
                    list(igraph::vcount(g), igraph::ecount(g), data.table::uniqueN(vt$community),
                         .window_modularity(g)))
    if (null_model) {
      # Same window with the bipartite data shuffled (degrees preserved):
      # what modularity looks like with no real structure at this size.
      g0 <- .with_seed(seed + p, build_window(keys, shuffle = TRUE)$graph)
      data.table::set(periods, p, "modularity_null", .window_modularity(g0))
    }
  }
  periods[, modularity_excess := modularity - data.table::fcoalesce(modularity_null, 0)]

  nodes <- data.table::rbindlist(node_list, fill = TRUE)
  edges_out <- data.table::rbindlist(edge_list, fill = TRUE)
  profiles <- data.table::rbindlist(prof_list, fill = TRUE)
  if (nrow(nodes) == 0) {
    stop("No window produced a network; try lower thresholds or longer windows.", call. = FALSE)
  }

  # Labels computed once across all windows, so a node keeps one label.
  lab <- labels_fun(unique(nodes$key))
  nodes[, label := lab[key]]
  nodes[, .size := get(size_col)]
  nodes[, .rank := get(rank_col)]

  # -- clusters -----------------------------------------------------------------
  clusters <- nodes[order(-.rank), list(
    n_nodes = .N,
    total = sum(.size),
    top_members = paste(utils::head(label, 5), collapse = "; ")
  ), by = list(period, community)]
  # Clusters in windows without real community structure are kept in the
  # tables but not tracked: matching arbitrary partitions only produces
  # spurious lineages.
  # (A window with a single cluster has modularity 0 by definition but is
  # not structureless, so only windows with 2+ trackable clusters count.)
  n_big <- clusters[n_nodes >= min_cluster_size, list(n_big = .N), by = period]
  periods[, weak_structure := FALSE]
  periods[n_big, weak_structure := i.n_big >= 2 & !is.na(modularity_excess) &
            modularity_excess < min_modularity_excess, on = "period"]
  weak <- periods[weak_structure == TRUE, period]
  clusters[, tracked := n_nodes >= min_cluster_size & !(period %in% weak)]
  if (length(weak) > 0) {
    message(sprintf(
      "%s over time: %d of %d windows have weak cluster structure (modularity %s < %.2f): %s. Their clusters are kept in the tables but not tracked.",
      .type_title(type), length(weak), sum(!is.na(periods$modularity)),
      if (null_model) "above shuffled null" else "", min_modularity_excess,
      paste(periods$label[weak], collapse = ", ")
    ))
  }

  if (nrow(profiles) > 0) {
    ref_lab <- labels_fun(unique(profiles$item))
    profiles[, label := ref_lab[item]]
    # Ordered by the idf-weighted value, so a reference everyone cites
    # doesn't head every cluster's list.
    top_refs <- profiles[order(-w)][, list(
      top_references = paste(utils::head(label, 5), collapse = "; ")
    ), by = list(period, community)]
    clusters[top_refs, top_references := i.top_references, on = c("period", "community")]
  }

  # -- matching, lineages, events -------------------------------------------------
  transitions <- if (match_on == "nodes") {
    .match_by_nodes(nodes, clusters, periods, match_threshold)
  } else {
    .match_by_profiles(profiles, clusters, periods, match_threshold)
  }
  transitions <- .classify_transitions(transitions)

  lin <- .assign_lineages(clusters, transitions, nrow(periods))
  clusters[lin, lineage := i.lineage, on = c("period", "community")]
  nodes[clusters, lineage := i.lineage, on = c("period", "community")]
  if (nrow(transitions) > 0) {
    transitions[clusters, from_lineage := i.lineage, on = c(from_period = "period", from_community = "community")]
    transitions[clusters, to_lineage := i.lineage, on = c(to_period = "period", to_community = "community")]
  } else {
    transitions[, `:=`(from_lineage = integer(0), to_lineage = integer(0))]
  }
  clusters <- .cluster_events(clusters, transitions, nrow(periods))
  lineages <- .lineage_table(clusters, nodes, profiles)

  # -- tidy up --------------------------------------------------------------------
  nodes[, c(".size", ".rank") := NULL]
  data.table::setcolorder(nodes, intersect(c("period", "key", "label", size_col, "community", "lineage"), names(nodes)))
  data.table::setorderv(nodes, c("period", rank_col), c(1L, -1L))
  total_name <- .total_name(size_col)
  data.table::setnames(clusters, "total", total_name)
  data.table::setcolorder(clusters, intersect(
    c("period", "community", "lineage", "n_nodes", total_name, "top_members", "top_references", "event"),
    names(clusters)
  ))
  clusters[, tracked := NULL]
  data.table::setorder(clusters, period, community)
  if (nrow(edges_out) > 0) data.table::setcolorder(edges_out, "period")
  if (nrow(profiles) > 0) {
    data.table::setcolorder(profiles, c("period", "community", "item", "label", "n", "w"))
    data.table::setorder(profiles, period, community, -w)
  }

  params <- c(params, list(
    type = type, unit_noun = unit_noun, size_col = size_col, rank_col = rank_col,
    match_on = match_on, min_modularity_excess = min_modularity_excess,
    null_model = null_model,
    window = window, step = step %||% window, breaks = breaks,
    cumulative = cumulative, match_threshold = match_threshold,
    min_cluster_size = min_cluster_size, units_without_year = n_no_year
  ))
  out <- list(
    periods = periods, nodes = nodes, edges = edges_out, clusters = clusters,
    transitions = transitions, lineages = lineages, params = params
  )
  if (nrow(profiles) > 0) out$profiles <- profiles
  structure(out, class = c(paste0("greylit_", type, "_time"), "greylit_network_time"))
}

# Modularity of the window's community partition, on the same edge weights
# community detection used.
.window_modularity <- function(g) {
  if (igraph::ecount(g) == 0) return(NA_real_)
  w <- if ("strength" %in% igraph::edge_attr_names(g)) igraph::E(g)$strength else igraph::E(g)$weight
  igraph::modularity(g, igraph::V(g)$community, weights = w)
}

# Evaluate expr with a fixed RNG seed, restoring the caller's RNG state.
.with_seed <- function(seed, expr) {
  old <- if (exists(".Random.seed", envir = globalenv())) get(".Random.seed", envir = globalenv()) else NULL
  on.exit(if (is.null(old)) rm(".Random.seed", envir = globalenv()) else assign(".Random.seed", old, envir = globalenv()))
  set.seed(seed)
  expr
}

.type_title <- function(type) {
  switch(type,
    cocitation = "Cocitation",
    coupling = "Bibliographic coupling",
    coauthorship = "Co-authorship"
  )
}

.total_name <- function(size_col) {
  switch(size_col,
    n_citations = "total_citations",
    n_references = "total_references",
    n_docs = "total_docs",
    paste0("total_", size_col)
  )
}

# Clusters compared by Jaccard over the nodes present in both windows.
.match_by_nodes <- function(nodes, clusters, periods, threshold) {
  tracked <- clusters[tracked == TRUE, list(period, community)]
  nt <- nodes[tracked, on = c("period", "community"), nomatch = NULL, list(period, community, key)]
  out <- list()
  for (p in seq_len(nrow(periods))[-1]) {
    common <- intersect(nodes[period == p - 1L, key], nodes[period == p, key])
    if (length(common) == 0) next
    ta <- nt[period == p - 1L & key %in% common, list(key, a_comm = community)]
    tb <- nt[period == p & key %in% common, list(key, b_comm = community)]
    shared <- ta[tb, on = "key", nomatch = NULL][, list(n_shared = .N), by = list(a_comm, b_comm)]
    if (nrow(shared) == 0) next
    shared[ta[, list(na = .N), by = a_comm], na := i.na, on = "a_comm"]
    shared[tb[, list(nb = .N), by = b_comm], nb := i.nb, on = "b_comm"]
    shared[, similarity := n_shared / (na + nb - n_shared)]
    shared <- shared[similarity >= threshold & n_shared >= 2]
    if (nrow(shared) == 0) next
    out[[length(out) + 1]] <- shared[, list(
      from_period = p - 1L, from_community = a_comm,
      to_period = p, to_community = b_comm, n_shared, similarity,
      a_width = as.numeric(n_shared), b_width = as.numeric(n_shared)
    )]
  }
  .bind_transitions(out)
}

# Clusters compared by cosine similarity of their (tf-idf weighted)
# reference profiles. Used when nodes don't recur across windows.
.match_by_profiles <- function(profiles, clusters, periods, threshold) {
  if (nrow(profiles) == 0) return(.bind_transitions(list()))
  tracked <- clusters[tracked == TRUE, list(period, community, n_nodes)]
  pt <- profiles[tracked, on = c("period", "community"), nomatch = NULL]
  norms <- pt[, list(norm = sqrt(sum(w^2))), by = list(period, community)]
  out <- list()
  for (p in seq_len(nrow(periods))[-1]) {
    pa <- pt[period == p - 1L, list(item, a_comm = community, wa = w)]
    pb <- pt[period == p, list(item, b_comm = community, wb = w)]
    if (nrow(pa) == 0 || nrow(pb) == 0) next
    dots <- pa[pb, on = "item", nomatch = NULL, allow.cartesian = TRUE][
      , list(dot = sum(wa * wb), n_shared = .N), by = list(a_comm, b_comm)]
    if (nrow(dots) == 0) next
    dots[norms[period == p - 1L], na := i.norm, on = c(a_comm = "community")]
    dots[norms[period == p], nb := i.norm, on = c(b_comm = "community")]
    dots[, similarity := dot / (na * nb)]
    dots <- dots[similarity >= threshold & n_shared >= 2]
    if (nrow(dots) == 0) next
    # Ribbon widths: a share of each block proportional to similarity, so
    # all of a block's ribbons always fit inside it.
    dots[tracked[period == p - 1L], size_a := i.n_nodes, on = c(a_comm = "community")]
    dots[tracked[period == p], size_b := i.n_nodes, on = c(b_comm = "community")]
    dots[, a_width := size_a * similarity / pmax(1, sum(similarity)), by = a_comm]
    dots[, b_width := size_b * similarity / pmax(1, sum(similarity)), by = b_comm]
    out[[length(out) + 1]] <- dots[, list(
      from_period = p - 1L, from_community = a_comm,
      to_period = p, to_community = b_comm, n_shared, similarity, a_width, b_width
    )]
  }
  .bind_transitions(out)
}

.bind_transitions <- function(out) {
  if (length(out) == 0) {
    return(data.table::data.table(
      from_period = integer(0), from_community = integer(0),
      to_period = integer(0), to_community = integer(0),
      n_shared = integer(0), similarity = numeric(0),
      a_width = numeric(0), b_width = numeric(0)
    ))
  }
  data.table::rbindlist(out)
}

.classify_transitions <- function(tr) {
  if (nrow(tr) == 0) {
    tr[, kind := character(0)]
    return(tr[])
  }
  tr[, out_deg := .N, by = list(from_period, from_community)]
  tr[, in_deg := .N, by = list(to_period, to_community)]
  tr[, kind := data.table::fcase(
    out_deg == 1 & in_deg == 1, "continue",
    out_deg > 1 & in_deg == 1, "split",
    out_deg == 1 & in_deg > 1, "merge",
    default = "split+merge"
  )]
  tr[, c("out_deg", "in_deg") := NULL]
  tr[]
}

# Greedy, strongest-match-first lineage assignment.
.assign_lineages <- function(clusters, transitions, n_periods) {
  tc <- clusters[tracked == TRUE, list(period, community, n_nodes)]
  tc[, lineage := NA_integer_]
  next_id <- 1L
  for (p in seq_len(n_periods)) {
    if (nrow(tc[period == p]) == 0) next
    tr <- transitions[to_period == p][order(-similarity, -n_shared)]
    if (nrow(tr) > 0) {
      tr[tc[period == p - 1L], from_lin := i.lineage, on = c(from_community = "community")]
      taken <- integer(0)
      for (i in seq_len(nrow(tr))) {
        b <- tr$to_community[i]
        l <- tr$from_lin[i]
        if (is.na(l) || l %in% taken) next
        if (!is.na(tc[period == p & community == b, lineage])) next
        tc[period == p & community == b, lineage := l]
        taken <- c(taken, l)
      }
    }
    # New lineages for anything unmatched, biggest first.
    for (b in tc[period == p & is.na(lineage)][order(-n_nodes)]$community) {
      tc[period == p & community == b, lineage := next_id]
      next_id <- next_id + 1L
    }
  }
  tc[, list(period, community, lineage)]
}

.cluster_events <- function(clusters, transitions, n_periods) {
  clusters[, `:=`(has_pred = FALSE, has_succ = FALSE)]
  if (nrow(transitions)) {
    has_in <- unique(transitions[, list(period = to_period, community = to_community)])
    has_out <- unique(transitions[, list(period = from_period, community = from_community)])
    clusters[has_in, has_pred := TRUE, on = c("period", "community")]
    clusters[has_out, has_succ := TRUE, on = c("period", "community")]
  }
  clusters[, event := data.table::fcase(
    !tracked, NA_character_,
    period == 1L, "start",
    !has_pred, "emerge",
    default = "continue"
  )]
  if (nrow(transitions)) {
    kind_in <- transitions[, list(k = paste(sort(unique(kind)), collapse = ",")),
                           by = list(period = to_period, community = to_community)]
    clusters[kind_in, event := data.table::fifelse(event == "continue" & grepl("merge", i.k), "merge",
      data.table::fifelse(event == "continue" & grepl("split", i.k), "split", event)
    ), on = c("period", "community")]
  }
  clusters[tracked & !has_succ & period < n_periods, event := paste0(event, "; dissolves after")]
  clusters[, c("has_pred", "has_succ") := NULL]
  clusters[]
}

# One row per lineage. Named after its most-cited references when
# reference profiles exist (coupling: a research front is best described by
# its intellectual base), otherwise after its top-ranked members.
.lineage_table <- function(clusters, nodes, profiles = NULL) {
  lc <- clusters[!is.na(lineage)]
  if (nrow(lc) == 0) {
    return(data.table::data.table(lineage = integer(0), name = character(0),
      first_period = integer(0), last_period = integer(0), n_periods = integer(0),
      peak_nodes = integer(0), top_members = character(0)))
  }
  if (!is.null(profiles) && nrow(profiles) > 0) {
    pl <- profiles[lc[, list(period, community, lineage)], on = c("period", "community"), nomatch = NULL]
    members <- pl[, list(score = sum(w)), by = list(lineage, label)]
  } else {
    members <- nodes[!is.na(lineage), list(score = sum(.rank)), by = list(lineage, label)]
  }
  members <- members[order(lineage, -score)]
  names_dt <- members[, list(
    name = paste(utils::head(label, 2), collapse = ", "),
    top_members = paste(utils::head(label, 5), collapse = "; ")
  ), by = lineage]
  out <- lc[, list(
    first_period = min(period), last_period = max(period),
    n_periods = data.table::uniqueN(period), peak_nodes = max(n_nodes)
  ), by = lineage]
  out <- names_dt[out, on = "lineage"]
  data.table::setcolorder(out, c("lineage", "name", "first_period", "last_period", "n_periods", "peak_nodes", "top_members"))
  data.table::setorder(out, lineage)
  out[]
}

#' @export
print.greylit_network_time <- function(x, ...) {
  p <- x$params
  what <- switch(p$type,
    cocitation = sprintf("cocitation over time: %s%s", p$level,
      if (identical(p$level, "authors")) sprintf(" (%s author)", p$author_scope) else ""),
    coupling = "bibliographic coupling over time",
    coauthorship = "co-authorship over time"
  )
  cat(sprintf("<greylit %s>\n", what))
  cat(sprintf("  %d windows (%s), clusters matched by %s >= %.2f\n",
    nrow(x$periods), if (p$cumulative) "cumulative" else "by year",
    if (p$match_on == "nodes") "shared-node Jaccard" else "reference-profile cosine",
    p$match_threshold))
  for (i in seq_len(nrow(x$periods))) {
    r <- x$periods[i]
    weak <- isTRUE(r$weak_structure)
    q <- if (is.na(r$modularity)) "  NA" else if (isTRUE(p$null_model) && !is.na(r$modularity_null)) {
      sprintf("%.2f (null %.2f)", r$modularity, r$modularity_null)
    } else sprintf("%.2f", r$modularity)
    cat(sprintf("    %-11s %6s %-12s %6s nodes  %3d clusters  Q = %s%s\n", r$label,
      format(r$n_docs, big.mark = ","), p$unit_noun, format(r$n_nodes, big.mark = ","), r$n_clusters,
      q, if (weak) "  (weak; not tracked)" else ""))
  }
  ev <- x$clusters[!is.na(event)]
  cnt <- function(pat) sum(grepl(pat, ev$event, perl = TRUE))
  cat(sprintf("  events: %d emerge, %d split, %d merge, %d dissolve\n",
    cnt("\\bemerge"), cnt("\\bsplit"), cnt("\\bmerge"), cnt("dissolves")))
  if (nrow(x$lineages) == 0) {
    cat("  0 lineages\n")
    return(invisible(x))
  }
  cat(sprintf("  %d lineages; longest-lived:\n", nrow(x$lineages)))
  top <- utils::head(x$lineages[order(-n_periods, -peak_nodes)], 6)
  for (i in seq_len(nrow(top))) {
    r <- top[i]
    cat(sprintf("    L%-3d %s to %s  %s\n", r$lineage,
      x$periods$label[r$first_period], x$periods$label[r$last_period],
      truncate_label(r$name, 50)))
  }
  invisible(x)
}

#' One window of an over-time analysis as a styled graph
#'
#' Rebuilds the graph for one window of [cocitation_over_time()],
#' [coupling_over_time()], or [coauthorship_over_time()] from the stored
#' tables, colored by lineage (with the same colors their `plot()` uses),
#' sized by the analysis's size measure, and labeled, ready for
#' [plot_network()] or [write_gephi_graphml()].
#'
#' @param x A `greylit_network_time` object.
#' @param period Window number (row of `x$periods`) or its label.
#' @param top_n Keep the `top_n` largest nodes (`Inf` for all).
#' @param label_top_n,max_colors Passed to [style_graph()].
#' @return An `igraph` graph.
#' @export
period_graph <- function(x, period, top_n = 150, label_top_n = 25, max_colors = 8) {
  size_col <- x$params$size_col
  p <- if (is.character(period)) match(period, x$periods$label) else as.integer(period)
  if (is.na(p) || p < 1 || p > nrow(x$periods)) stop("Unknown period: ", period, call. = FALSE)
  nv <- x$nodes[x$nodes$period == p]
  ne <- if (nrow(x$edges)) x$edges[x$edges$period == p] else x$edges
  if (nrow(nv) == 0) return(igraph::make_empty_graph(directed = FALSE))
  vdf <- as.data.frame(nv[, setdiff(names(nv), "period"), with = FALSE])
  edf <- if (nrow(ne)) as.data.frame(ne[, setdiff(names(ne), "period"), with = FALSE]) else
    data.frame(from = character(0), to = character(0))
  g <- igraph::graph_from_data_frame(edf, directed = FALSE, vertices = vdf)
  if (is.finite(top_n)) g <- prune_graph(g, top_n = top_n, by = size_col)
  g <- style_graph(g, color_by = NULL, size_by = size_col, label = "label",
                   label_top_n = label_top_n, label_by_metric = size_col,
                   edge_color_by = "none")
  pal <- .lineage_palette(x$lineages, max_colors)
  col <- unname(pal[as.character(igraph::V(g)$lineage)])
  col[is.na(col)] <- "#BDBDBD"
  igraph::V(g)$color <- col
  igraph::V(g)$frame.color <- .shade(col, 0.7)
  g
}

# lineage id (character) -> color; the max_colors largest lineages get a
# color, the rest are left out (caller uses grey).
.lineage_palette <- function(lineages, max_colors) {
  if (nrow(lineages) == 0) return(character(0))
  top <- utils::head(lineages[order(-peak_nodes * n_periods, lineage)], max_colors)$lineage
  top <- sort(top)
  stats::setNames(.default_qualitative(length(top)), as.character(top))
}

#' Plot an over-time network analysis
#'
#' Works for [cocitation_over_time()], [coupling_over_time()], and
#' [coauthorship_over_time()] results.
#'
#' `type = "flow"` (default) draws each window's tracked clusters as stacked
#' blocks (height = number of nodes) with ribbons between matched clusters
#' in consecutive windows, colored by lineage: the standard way to read
#' emergence, splits, and merges at a glance. With shared-node matching a
#' ribbon's width is the number of shared nodes; with reference-profile
#' matching (coupling) it is the block's height scaled by similarity.
#' `type = "panels"` draws one network per window. When nodes recur across
#' windows (cocitation, co-authorship) all panels share one layout, so a
#' node keeps its position and movement between clusters shows as a color
#' change; otherwise each window is laid out on its own.
#'
#' @param x A `greylit_network_time` object.
#' @param type `"flow"` or `"panels"`.
#' @param max_colors Lineages with their own color (the rest are grey).
#' @param top_n For panels: nodes per window (largest first).
#' @param label_top_n For panels: labels per window.
#' @param label_size Label text size.
#' @param ncol For panels: number of columns.
#' @param title Plot title.
#' @param seed Layout/label seed.
#' @param ... Unused.
#' @return A `ggplot` object.
#' @export
plot.greylit_network_time <- function(x, type = c("flow", "panels"), max_colors = 8,
                                      top_n = 60, label_top_n = 8, label_size = 2.6,
                                      ncol = NULL, title = NULL, seed = 1, ...) {
  type <- match.arg(type)
  for (p in c("ggplot2", if (type == "panels") "ggrepel")) {
    if (!requireNamespace(p, quietly = TRUE)) {
      stop("plot(type = \"", type, "\") needs the '", p, "' package.", call. = FALSE)
    }
  }
  pal <- .lineage_palette(x$lineages, max_colors)
  if (type == "flow") .plot_flow(x, pal, title) else
    .plot_panels(x, pal, top_n, label_top_n, label_size, ncol, title, seed)
}

.plot_title <- function(x, suffix) {
  p <- x$params
  lead <- switch(p$type,
    cocitation = sprintf("%s cocitation", if (identical(p$level, "authors")) "Author" else "Document"),
    coupling = "Bibliographic coupling",
    coauthorship = "Co-authorship"
  )
  paste(lead, suffix)
}

.lineage_legend <- function(x, pal) {
  nm <- x$lineages$name[match(as.integer(names(pal)), x$lineages$lineage)]
  stats::setNames(paste0("L", names(pal), ": ", truncate_label(nm, 34)), names(pal))
}

.plot_flow <- function(x, pal, title) {
  bw <- 0.22
  cl <- x$clusters[!is.na(lineage)]
  if (nrow(cl) == 0) stop("No tracked clusters to plot.", call. = FALSE)
  gap <- 0.04 * max(cl[, list(s = sum(n_nodes)), by = period]$s)
  # Stable vertical order: by lineage id, so each stream stays in its lane.
  cl <- cl[order(period, lineage)]
  cl[, ymax := cumsum(n_nodes + gap) - gap, by = period]
  cl[, ymin := ymax - n_nodes]
  cl[, fillc := ifelse(as.character(lineage) %in% names(pal), as.character(lineage), "other")]

  tr <- data.table::copy(x$transitions)
  ribbons <- NULL
  if (nrow(tr) > 0) {
    tr[cl, `:=`(a_min = i.ymin, a_lin = i.lineage), on = c(from_period = "period", from_community = "community")]
    tr[cl, `:=`(b_min = i.ymin, b_lin = i.lineage), on = c(to_period = "period", to_community = "community")]
    tr <- tr[!is.na(a_min) & !is.na(b_min)]
    # Stack outgoing ribbons within each source block (ordered by target
    # position) and incoming ribbons within each target block.
    tr <- tr[order(from_period, from_community, b_min)]
    tr[, a0 := a_min + cumsum(a_width) - a_width, by = list(from_period, from_community)]
    tr <- tr[order(to_period, to_community, a_min)]
    tr[, b0 := b_min + cumsum(b_width) - b_width, by = list(to_period, to_community)]
    t <- seq(0, 1, length.out = 32)
    s <- (1 - cos(pi * t)) / 2
    ribbons <- data.table::rbindlist(lapply(seq_len(nrow(tr)), function(i) {
      r <- tr[i]
      x0 <- r$from_period + bw / 2
      x1 <- r$to_period - bw / 2
      xs <- x0 + (x1 - x0) * t
      lo <- r$a0 + (r$b0 - r$a0) * s
      hi <- (r$a0 + r$a_width) + ((r$b0 + r$b_width) - (r$a0 + r$a_width)) * s
      lin <- as.character(r$b_lin)
      data.table::data.table(id = i, x = c(xs, rev(xs)), y = c(lo, rev(hi)),
                             fillc = if (lin %in% names(pal)) lin else "other")
    }))
  }

  fills <- c(pal, other = "#BDBDBD")
  leg <- c(.lineage_legend(x, pal), other = "Other / short-lived")
  per <- x$periods
  p <- x$params
  subtitle <- if (p$match_on == "nodes") {
    sprintf("Block height = nodes in cluster; ribbons = shared nodes (Jaccard >= %.2f)", p$match_threshold)
  } else {
    sprintf("Block height = documents in cluster; ribbons = reference-profile similarity (cosine >= %.2f)", p$match_threshold)
  }

  gg <- ggplot2::ggplot()
  if (!is.null(ribbons)) {
    gg <- gg + ggplot2::geom_polygon(
      data = ribbons, ggplot2::aes(x = x, y = y, group = id, fill = fillc),
      alpha = 0.35, colour = NA
    )
  }
  gg + ggplot2::geom_rect(
    data = cl,
    ggplot2::aes(xmin = period - bw / 2, xmax = period + bw / 2, ymin = ymin, ymax = ymax, fill = fillc),
    colour = "white", linewidth = 0.3
  ) +
    ggplot2::scale_fill_manual(values = fills, breaks = names(leg), labels = leg, name = "Lineage") +
    ggplot2::scale_x_continuous(breaks = per$period, labels = per$label, expand = ggplot2::expansion(add = 0.3)) +
    ggplot2::labs(
      title = title %||% .plot_title(x, "over time"),
      subtitle = subtitle,
      x = if (p$type == "cocitation") "Citing years" else "Years", y = NULL
    ) +
    ggplot2::theme_minimal(base_family = "sans") +
    ggplot2::theme(
      panel.grid = ggplot2::element_blank(),
      axis.text.y = ggplot2::element_blank(),
      legend.position = "right"
    )
}

.plot_panels <- function(x, pal, top_n, label_top_n, label_size, ncol, title, seed) {
  size_col <- x$params$size_col
  # copy(): `:=` on x$nodes itself would modify the caller's object.
  nodes <- data.table::copy(x$nodes)[, .sz := get(size_col)]
  nodes <- nodes[order(period, -.sz)][, utils::head(.SD, top_n), by = period]
  ed <- x$edges
  ed <- ed[paste(period, from) %in% paste(nodes$period, nodes$key) &
           paste(period, to) %in% paste(nodes$period, nodes$key)]
  wcol <- if ("strength" %in% names(ed)) "strength" else "weight"

  # One shared layout when nodes recur across windows; otherwise one per
  # window, rescaled to a common box.
  if (x$params$match_on == "nodes") {
    keys <- unique(nodes$key)
    agg <- ed[, list(w = sum(get(wcol))), by = list(from, to)]
    ug <- igraph::graph_from_data_frame(agg, directed = FALSE, vertices = data.frame(name = keys))
    lay <- layout_network(ug, weight_attr = "w", seed = seed)
    # (not data.table(key = ...): `key` is data.table()'s keying argument)
    pos <- data.table::as.data.table(list(key = keys, x = lay[, 1], y = lay[, 2]))
    nodes <- nodes[pos, on = "key", nomatch = NULL]
    seg <- ed[pos, on = c(from = "key"), nomatch = NULL][, `:=`(x0 = x, y0 = y)]
    seg[, c("x", "y") := NULL]
    seg <- seg[pos, on = c(to = "key"), nomatch = NULL]
  } else {
    pos <- data.table::rbindlist(lapply(unique(nodes$period), function(p) {
      k <- nodes[period == p, key]
      e <- ed[period == p, list(from, to, w = get(wcol))]
      gp <- igraph::graph_from_data_frame(e, directed = FALSE, vertices = data.frame(name = k))
      lay <- layout_network(gp, weight_attr = "w", seed = seed)
      rs <- function(v) if (diff(range(v)) == 0) v * 0 else (v - min(v)) / diff(range(v))
      data.table::as.data.table(list(period = p, key = k, x = rs(lay[, 1]), y = rs(lay[, 2])))
    }))
    nodes <- nodes[pos, on = c("period", "key"), nomatch = NULL]
    seg <- ed[pos, on = c("period", from = "key"), nomatch = NULL][, `:=`(x0 = x, y0 = y)]
    seg[, c("x", "y") := NULL]
    seg <- seg[pos, on = c("period", to = "key"), nomatch = NULL]
  }

  nodes[, fillc := ifelse(as.character(lineage) %in% names(pal), as.character(lineage), "other")]
  nodes[, plabel := ifelse(seq_len(.N) <= label_top_n, label, NA_character_), by = period]
  # Hoisted: inside data.table's [ ], `x` would mean the layout column.
  per_lab <- stats::setNames(x$periods$label, x$periods$period)
  per_levels <- x$periods$label
  nodes[, panel := factor(per_lab[as.character(period)], levels = per_levels)]
  seg[, panel := factor(per_lab[as.character(period)], levels = per_levels)]
  seg[, alpha := .auto_edge_alpha(.N), by = period]

  fills <- c(pal, other = "#BDBDBD")
  leg <- c(.lineage_legend(x, pal), other = "Other / short-lived")
  lab <- nodes[!is.na(plabel)]

  ggplot2::ggplot() +
    ggplot2::geom_segment(data = seg,
      ggplot2::aes(x = x0, y = y0, xend = x, yend = y, alpha = alpha),
      colour = "#9E9E9E", linewidth = 0.2) +
    ggplot2::scale_alpha_identity() +
    ggplot2::geom_point(data = nodes[order(.sz)],
      ggplot2::aes(x = x, y = y, size = .sz, fill = fillc),
      shape = 21, colour = "white", stroke = 0.25) +
    ggrepel::geom_text_repel(data = lab,
      ggplot2::aes(x = x, y = y, label = plabel),
      size = label_size, colour = "#212121", bg.colour = "white", bg.r = 0.15,
      min.segment.length = 0.1, segment.colour = "#616161", segment.size = 0.2,
      max.overlaps = 20, seed = seed) +
    ggplot2::facet_wrap(~panel, ncol = ncol) +
    ggplot2::scale_fill_manual(values = fills, breaks = names(leg), labels = leg, name = "Lineage") +
    ggplot2::scale_size_area(max_size = 6, guide = "none") +
    ggplot2::guides(fill = ggplot2::guide_legend(override.aes = list(size = 4))) +
    ggplot2::coord_equal(clip = "off") +
    ggplot2::labs(title = title %||% .plot_title(x, "by window")) +
    ggplot2::theme_void(base_family = "sans") +
    ggplot2::theme(strip.text = ggplot2::element_text(face = "bold", margin = ggplot2::margin(b = 4)),
                   legend.position = "right",
                   plot.margin = ggplot2::margin(8, 8, 8, 8))
}
