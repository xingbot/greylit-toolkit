#' Cocitation analysis over time windows
#'
#' Runs [cocitation_analysis()]'s pipeline separately for each time window
#' and tracks how clusters (research fronts, or schools of thought at the
#' author level) persist, split, merge, emerge, and dissolve from one window
#' to the next.
#'
#' **Which year.** A cocitation happens when a document cites two works, so
#' windows are defined by the *citing* document's year (the `year` column of
#' `vertices` for each `source_key`), not by the cited works' years. Citing
#' documents with no year are left out, with a message giving the count.
#'
#' **Matching clusters across windows.** Clusters in consecutive windows are
#' compared by Jaccard similarity *over the nodes present in both windows*:
#' shared nodes / nodes of either cluster, counting only nodes that appear
#' in both windows. Restricting to shared nodes
#' means a front that keeps its core but picks up many newly cited works
#' still reads as continuing, rather than as dissolving because its node
#' set grew. Pairs at or above `match_threshold` (default `0.3`, following
#' Greene, Doyle & Cunningham 2010) are matches, and each transition is
#' classified as `continue`, `split`, `merge`, or `split+merge`; clusters with
#' no match are `emerge` (no predecessor) or `dissolve` (no successor).
#'
#' **Lineages.** Matches are chained into lineages so the same front keeps
#' the same id, and color, across windows. When a cluster splits, the
#' best-matching child continues the lineage and the others start new ones;
#' when clusters merge, the lineage of the best-matching parent continues.
#' Clusters smaller than `min_cluster_size` are kept in the node tables but
#' not tracked.
#'
#' @inheritParams cocitation_analysis
#' @param window Window length in years (default `5`).
#' @param step Years between window starts (default: `window`, i.e.
#'   non-overlapping). Use `step < window` for sliding windows, which smooth
#'   out year-to-year noise in small corpora.
#' @param breaks Alternatively, explicit window boundaries: a sorted numeric
#'   vector; window `i` covers `breaks[i] <= year < breaks[i + 1]`.
#'   Overrides `window`/`step`.
#' @param cumulative If `TRUE`, every window starts at the first year (each
#'   window shows the field as it stood at the window's end).
#' @param year_range Optional `c(from, to)` limiting the citing years used.
#' @param match_threshold Minimum Jaccard similarity for two clusters in
#'   consecutive windows to be considered the same front.
#' @param min_cluster_size Clusters smaller than this are not tracked.
#' @param min_citations,min_weight,max_nodes,max_edges Applied *per window*
#'   (the scale-safety adjustments are made per window and recorded in
#'   `$periods`). `min_citations` defaults to `2`, the same as
#'   [cocitation_analysis()]; with short windows on a small corpus consider
#'   `1`.
#'
#' @return An object of class `greylit_cocitation_time`, a list of
#'   `data.table`s:
#'   - `periods`: one row per window (`period`, `label`, `start`, `end`,
#'     `n_citing_docs`, `n_nodes`, `n_edges`, `n_clusters`, and the
#'     `min_citations`/`min_weight` actually used);
#'   - `nodes`: one row per node per window (`period`, `key`, `label`,
#'     `n_citations`, `community`, `lineage`, `degree`, `strength`,
#'     `pagerank`);
#'   - `edges`: one row per edge per window (`period`, `from`, `to`,
#'     `weight`, `strength`);
#'   - `clusters`: one row per cluster per window (`period`, `community`,
#'     `lineage`, `n_nodes`, `total_citations`, `top_members`, `event`);
#'   - `transitions`: matched cluster pairs between consecutive windows
#'     (`from_period`, `from_community`, `to_period`, `to_community`,
#'     `n_shared`, `jaccard`, `kind`, `from_lineage`, `to_lineage`);
#'   - `lineages`: one row per lineage (`lineage`, `name`, `first_period`,
#'     `last_period`, `n_periods`, `peak_nodes`, `top_members`);
#'   - `params`: settings used.
#'
#'   `plot()` draws a flow diagram of lineages over time (`type = "flow"`) or
#'   one network panel per window on a shared layout (`type = "panels"`);
#'   [period_graph()] returns one window as a styled `igraph`.
#' @export
cocitation_over_time <- function(edges, vertices,
                                 level = c("documents", "authors"),
                                 window = 5, step = NULL, breaks = NULL,
                                 cumulative = FALSE, year_range = NULL,
                                 match_threshold = 0.3, min_cluster_size = 3,
                                 author_scope = c("first", "all"),
                                 min_citations = 2, min_weight = 1,
                                 normalize = "salton",
                                 max_refs_per_doc = Inf, max_nodes = 20000,
                                 max_edges = 1e6,
                                 community_method = c("louvain", "leiden", "walktrap"),
                                 resolution = 1,
                                 aliases = NULL, merge_variants = TRUE, sep = NULL,
                                 seed = 1) {
  level <- match.arg(level)
  author_scope <- match.arg(author_scope)
  community_method <- match.arg(community_method)
  v <- data.table::as.data.table(vertices)
  if (!all(c("key", "year") %in% names(v))) {
    stop("`vertices` needs `key` and `year` columns to place citing documents in time.", call. = FALSE)
  }
  if (level == "authors" && !"authors" %in% names(v)) {
    stop("level = \"authors\" needs an `authors` column in `vertices`.", call. = FALSE)
  }

  e <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  e[, cite_year := suppressWarnings(as.integer(v$year[match(source_key, v$key)]))]
  n_src <- data.table::uniqueN(e$source_key)
  n_src_no_year <- data.table::uniqueN(e[is.na(cite_year), source_key])
  if (n_src_no_year > 0) {
    message(sprintf(
      "Cocitation over time: %s of %s citing documents (%.0f%%) have no year and were left out.",
      format(n_src_no_year, big.mark = ","), format(n_src, big.mark = ","),
      100 * n_src_no_year / n_src
    ))
  }
  e <- e[!is.na(cite_year)]
  if (!is.null(year_range)) e <- e[cite_year >= year_range[1] & cite_year <= year_range[2]]
  if (nrow(e) == 0) stop("No citations with a citing-document year in range.", call. = FALSE)

  periods <- .make_periods(range(e$cite_year), window, step %||% window, breaks, cumulative)

  # -- one network per window -------------------------------------------------
  node_list <- edge_list <- vector("list", nrow(periods))
  periods[, `:=`(n_citing_docs = 0L, n_nodes = 0L, n_edges = 0L, n_clusters = 0L,
                 min_citations = NA_integer_, min_weight = NA_integer_)]
  for (p in seq_len(nrow(periods))) {
    ep <- e[cite_year >= periods$start[p] & cite_year <= periods$end[p]]
    data.table::set(periods, p, "n_citing_docs", data.table::uniqueN(ep$source_key))
    if (nrow(ep) < 2) next
    net <- .cocitation_network(ep, vertices, level, author_scope, min_citations,
      min_weight, normalize, max_refs_per_doc, max_nodes, max_edges,
      community_method, resolution, aliases, merge_variants, sep, seed,
      quiet = TRUE
    )
    g <- net$graph
    data.table::set(periods, p, c("min_citations", "min_weight"),
                    list(net$min_citations, net$min_weight))
    if (igraph::vcount(g) == 0) next

    vt <- data.table::as.data.table(igraph::as_data_frame(g, what = "vertices"))
    keep <- intersect(c("name", "n_citations", "community", "degree", "strength", "pagerank"), names(vt))
    vt <- vt[, keep, with = FALSE]
    data.table::setnames(vt, "name", "key")
    vt[, period := p]
    node_list[[p]] <- vt

    et <- data.table::as.data.table(igraph::as_data_frame(g, what = "edges"))
    et[, period := p]
    edge_list[[p]] <- et

    data.table::set(periods, p, c("n_nodes", "n_edges", "n_clusters"),
                    list(igraph::vcount(g), igraph::ecount(g), data.table::uniqueN(vt$community)))
  }

  nodes <- data.table::rbindlist(node_list, fill = TRUE)
  edges_out <- data.table::rbindlist(edge_list, fill = TRUE)
  if (nrow(nodes) == 0) stop("No window produced a cocitation network; try lower min_citations or longer windows.", call. = FALSE)

  # Labels computed once over every node that appears in any window, so the
  # same work carries the same "Surname Year[a]" label in every window.
  lab <- .global_labels(unique(nodes$key), v, level)
  nodes[, label := lab[key]]

  # -- clusters, matching, lineages ------------------------------------------
  clusters <- nodes[order(-n_citations), list(
    n_nodes = .N,
    total_citations = sum(n_citations),
    top_members = paste(utils::head(label, 5), collapse = "; ")
  ), by = list(period, community)]
  clusters[, tracked := n_nodes >= min_cluster_size]

  transitions <- .match_clusters(nodes, clusters, periods, match_threshold)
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
  lineages <- .lineage_table(clusters, nodes)

  data.table::setcolorder(nodes, c("period", "key", "label", "n_citations", "community", "lineage"))
  data.table::setorder(nodes, period, -n_citations)
  data.table::setcolorder(clusters, c("period", "community", "lineage", "n_nodes", "total_citations", "top_members", "event"))
  clusters[, tracked := NULL]
  data.table::setorder(clusters, period, community)
  if (nrow(edges_out) > 0) data.table::setcolorder(edges_out, "period")

  structure(
    list(
      periods = periods, nodes = nodes, edges = edges_out, clusters = clusters,
      transitions = transitions, lineages = lineages,
      params = list(
        level = level, author_scope = if (level == "authors") author_scope,
        window = window, step = step %||% window, breaks = breaks,
        cumulative = cumulative, match_threshold = match_threshold,
        min_cluster_size = min_cluster_size, min_citations = min_citations,
        min_weight = min_weight, normalize = normalize,
        community_method = community_method, resolution = resolution,
        citing_docs_without_year = n_src_no_year
      )
    ),
    class = "greylit_cocitation_time"
  )
}

# Window table: period, start, end (inclusive), label.
.make_periods <- function(yr, window, step, breaks, cumulative) {
  if (!is.null(breaks)) {
    breaks <- sort(unique(as.integer(breaks)))
    if (length(breaks) < 2) stop("`breaks` needs at least two values.", call. = FALSE)
    start <- utils::head(breaks, -1)
    end <- breaks[-1] - 1L
  } else {
    if (window < 1 || step < 1) stop("`window` and `step` must be >= 1.", call. = FALSE)
    start <- seq(yr[1], yr[2], by = step)
    end <- pmin(start + window - 1L, yr[2])
    # With sliding windows the last few starts all end at yr[2]; keep only
    # the first (longest) of those.
    keep <- !duplicated(end)
    start <- start[keep]
    end <- end[keep]
  }
  if (cumulative) start <- rep(min(start), length(start))
  out <- data.table::data.table(
    period = seq_along(start), start = as.integer(start), end = as.integer(end)
  )
  out[, label := ifelse(start == end, as.character(start), paste0(start, "\u2013", end))]
  out[]
}

.global_labels <- function(keys, v, level) {
  if (level == "authors") return(stats::setNames(keys, keys))
  rows <- v[match(keys, v$key)]
  lab <- short_labels(
    if ("authors" %in% names(rows)) rows$authors else rep(NA, length(keys)),
    rows$year,
    if ("title" %in% names(rows)) rows$title else NULL
  )
  lab[is.na(lab)] <- keys[is.na(lab)]
  stats::setNames(lab, keys)
}

# Jaccard over nodes present in both windows, for every pair of tracked
# clusters in consecutive windows that share at least one node.
.match_clusters <- function(nodes, clusters, periods, threshold) {
  empty <- data.table::data.table(
    from_period = integer(0), from_community = integer(0),
    to_period = integer(0), to_community = integer(0),
    n_shared = integer(0), jaccard = numeric(0), kind = character(0)
  )
  tracked <- clusters[tracked == TRUE, list(period, community)]
  nt <- nodes[tracked, on = c("period", "community"), nomatch = NULL, list(period, community, key)]
  out <- list()
  for (p in seq_len(nrow(periods))[-1]) {
    a <- nodes[period == p - 1L, list(key, a_comm = community)]
    b <- nodes[period == p, list(key, b_comm = community)]
    common <- intersect(a$key, b$key)
    if (length(common) == 0) next
    ta <- nt[period == p - 1L, list(key, a_comm = community)]
    tb <- nt[period == p, list(key, b_comm = community)]
    ta <- ta[key %in% common]
    tb <- tb[key %in% common]
    shared <- ta[tb, on = "key", nomatch = NULL][, list(n_shared = .N), by = list(a_comm, b_comm)]
    if (nrow(shared) == 0) next
    size_a <- ta[, list(na = .N), by = a_comm]
    size_b <- tb[, list(nb = .N), by = b_comm]
    shared[size_a, na := i.na, on = "a_comm"]
    shared[size_b, nb := i.nb, on = "b_comm"]
    shared[, jaccard := n_shared / (na + nb - n_shared)]
    shared <- shared[jaccard >= threshold & n_shared >= 2]
    if (nrow(shared) == 0) next
    out[[length(out) + 1]] <- shared[, list(
      from_period = p - 1L, from_community = a_comm,
      to_period = p, to_community = b_comm, n_shared, jaccard
    )]
  }
  if (length(out) == 0) return(empty)
  tr <- data.table::rbindlist(out)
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
    cur <- tc[period == p]
    if (nrow(cur) == 0) next
    tr <- transitions[to_period == p][order(-jaccard, -n_shared)]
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
    new <- tc[period == p & is.na(lineage)][order(-n_nodes)]$community
    for (b in new) {
      tc[period == p & community == b, lineage := next_id]
      next_id <- next_id + 1L
    }
  }
  tc[, list(period, community, lineage)]
}

.cluster_events <- function(clusters, transitions, n_periods) {
  has_in <- if (nrow(transitions)) unique(transitions[, list(period = to_period, community = to_community)]) else NULL
  has_out <- if (nrow(transitions)) unique(transitions[, list(period = from_period, community = from_community)]) else NULL
  clusters[, `:=`(has_pred = FALSE, has_succ = FALSE)]
  if (!is.null(has_in)) clusters[has_in, has_pred := TRUE, on = c("period", "community")]
  if (!is.null(has_out)) clusters[has_out, has_succ := TRUE, on = c("period", "community")]
  kind_in <- if (nrow(transitions)) {
    transitions[, list(k = paste(sort(unique(kind)), collapse = ",")), by = list(period = to_period, community = to_community)]
  } else NULL
  clusters[, event := data.table::fcase(
    !tracked, NA_character_,
    period == 1L, "start",
    !has_pred, "emerge",
    default = "continue"
  )]
  if (!is.null(kind_in)) {
    clusters[kind_in, event := data.table::fifelse(event == "continue" & grepl("merge", i.k), "merge",
      data.table::fifelse(event == "continue" & grepl("split", i.k), "split", event)
    ), on = c("period", "community")]
  }
  clusters[tracked & !has_succ & period < n_periods, event := paste0(event, "; dissolves after")]
  clusters[, c("has_pred", "has_succ") := NULL]
  clusters[]
}

.lineage_table <- function(clusters, nodes) {
  lc <- clusters[!is.na(lineage)]
  if (nrow(lc) == 0) {
    return(data.table::data.table(lineage = integer(0), name = character(0),
      first_period = integer(0), last_period = integer(0), n_periods = integer(0),
      peak_nodes = integer(0), top_members = character(0)))
  }
  # Name each lineage after its most-cited members across its whole life.
  members <- nodes[!is.na(lineage), list(cites = sum(n_citations)), by = list(lineage, label)]
  members <- members[order(lineage, -cites)]
  names_dt <- members[, list(
    name = paste(utils::head(label, 2), collapse = ", "),
    top_members = paste(utils::head(label, 5), collapse = "; ")
  ), by = lineage]
  out <- lc[, list(
    first_period = min(period), last_period = max(period),
    n_periods = data.table::uniqueN(period), peak_nodes = max(n_nodes)
  ), by = lineage]
  out <- out[names_dt, on = "lineage"]
  data.table::setcolorder(out, c("lineage", "name"))
  data.table::setorder(out, lineage)
  out[]
}

#' @export
print.greylit_cocitation_time <- function(x, ...) {
  p <- x$params
  cat(sprintf("<greylit cocitation over time: %s%s>\n", p$level,
    if (identical(p$level, "authors")) sprintf(" (%s author)", p$author_scope) else ""))
  cat(sprintf("  %d windows (%s), clusters matched at Jaccard >= %.2f\n",
    nrow(x$periods), if (p$cumulative) "cumulative" else "by citing year", p$match_threshold))
  for (i in seq_len(nrow(x$periods))) {
    r <- x$periods[i]
    cat(sprintf("    %-11s %6s citing docs  %6s nodes  %3d clusters\n", r$label,
      format(r$n_citing_docs, big.mark = ","), format(r$n_nodes, big.mark = ","), r$n_clusters))
  }
  ev <- x$clusters[!is.na(event)]
  cnt <- function(pat) sum(grepl(pat, ev$event, perl = TRUE))
  cat(sprintf("  events: %d emerge, %d split, %d merge, %d dissolve\n",
    cnt("\\bemerge"), cnt("\\bsplit"), cnt("\\bmerge"), cnt("dissolves")))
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

#' One window of a cocitation-over-time analysis as a styled graph
#'
#' Rebuilds the graph for one window from the stored tables, colored by
#' lineage (with the same colors [plot.greylit_cocitation_time()] uses), sized
#' by citations, and labeled — ready for [plot_network()] or
#' [write_gephi_graphml()].
#'
#' @param x A `greylit_cocitation_time` object.
#' @param period Window number (row of `x$periods`) or its label.
#' @param top_n Keep the `top_n` most-cited nodes (`Inf` for all).
#' @param label_top_n,max_colors Passed to [style_graph()].
#' @return An `igraph` graph.
#' @export
period_graph <- function(x, period, top_n = 150, label_top_n = 25, max_colors = 8) {
  p <- if (is.character(period)) match(period, x$periods$label) else as.integer(period)
  if (is.na(p) || p < 1 || p > nrow(x$periods)) stop("Unknown period: ", period, call. = FALSE)
  nv <- x$nodes[x$nodes$period == p]
  ne <- if (nrow(x$edges)) x$edges[x$edges$period == p] else x$edges
  if (nrow(nv) == 0) return(igraph::make_empty_graph(directed = FALSE))
  vdf <- as.data.frame(nv[, setdiff(names(nv), "period"), with = FALSE])
  edf <- if (nrow(ne)) as.data.frame(ne[, setdiff(names(ne), "period"), with = FALSE]) else
    data.frame(from = character(0), to = character(0))
  g <- igraph::graph_from_data_frame(edf, directed = FALSE, vertices = vdf)
  if (is.finite(top_n)) g <- prune_graph(g, top_n = top_n, by = "n_citations")
  g <- style_graph(g, color_by = NULL, size_by = "n_citations", label = "label",
                   label_top_n = label_top_n, label_by_metric = "n_citations",
                   edge_color_by = "none")
  pal <- .lineage_palette(x$lineages, max_colors)
  lin <- as.character(igraph::V(g)$lineage)
  col <- unname(pal[lin])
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

#' Plot cocitation over time
#'
#' `type = "flow"` (default) draws each window's tracked clusters as stacked
#' blocks (height = number of nodes) with ribbons between matched clusters
#' in consecutive windows (width = shared nodes), colored by lineage: the
#' standard way to read emergence, splits, and merges at a glance.
#' `type = "panels"` draws one network per window on a single shared layout,
#' so a node sits in the same place in every panel and movement between
#' clusters is visible as a color change.
#'
#' @param x A `greylit_cocitation_time` object.
#' @param type `"flow"` or `"panels"`.
#' @param max_colors Lineages with their own color (the rest are grey).
#' @param top_n For panels: nodes per window (most cited).
#' @param label_top_n For panels: labels per window.
#' @param label_size Label text size.
#' @param ncol For panels: number of columns.
#' @param title Plot title.
#' @param seed Layout/label seed.
#' @param ... Unused.
#' @return A `ggplot` object.
#' @export
plot.greylit_cocitation_time <- function(x, type = c("flow", "panels"), max_colors = 8,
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
    tr[, a0 := a_min + cumsum(n_shared) - n_shared, by = list(from_period, from_community)]
    tr <- tr[order(to_period, to_community, a_min)]
    tr[, b0 := b_min + cumsum(n_shared) - n_shared, by = list(to_period, to_community)]
    t <- seq(0, 1, length.out = 32)
    s <- (1 - cos(pi * t)) / 2
    ribbons <- data.table::rbindlist(lapply(seq_len(nrow(tr)), function(i) {
      r <- tr[i]
      x0 <- r$from_period + bw / 2
      x1 <- r$to_period - bw / 2
      xs <- x0 + (x1 - x0) * t
      lo <- r$a0 + (r$b0 - r$a0) * s
      hi <- lo + r$n_shared
      lin <- as.character(r$b_lin)
      data.table::data.table(id = i, x = c(xs, rev(xs)), y = c(lo, rev(hi)),
                             fillc = if (lin %in% names(pal)) lin else "other")
    }))
  }

  fills <- c(pal, other = "#BDBDBD")
  leg <- c(.lineage_legend(x, pal), other = "Other / short-lived")
  per <- x$periods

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
      title = title %||% sprintf("%s cocitation over time",
        if (x$params$level == "authors") "Author" else "Document"),
      subtitle = sprintf("Block height = nodes in cluster; ribbons = shared nodes (Jaccard >= %.2f)",
        x$params$match_threshold),
      x = "Citing years", y = NULL
    ) +
    ggplot2::theme_minimal(base_family = "sans") +
    ggplot2::theme(
      panel.grid = ggplot2::element_blank(),
      axis.text.y = ggplot2::element_blank(),
      legend.position = "right"
    )
}

.plot_panels <- function(x, pal, top_n, label_top_n, label_size, ncol, title, seed) {
  nodes <- x$nodes[order(period, -n_citations)][, utils::head(.SD, top_n), by = period]
  keys <- unique(nodes$key)
  ed <- x$edges
  ed <- ed[paste(period, from) %in% paste(nodes$period, nodes$key) &
           paste(period, to) %in% paste(nodes$period, nodes$key)]
  wcol <- if ("strength" %in% names(ed)) "strength" else "weight"
  agg <- ed[, list(w = sum(get(wcol))), by = list(from, to)]
  ug <- igraph::graph_from_data_frame(agg, directed = FALSE, vertices = data.frame(name = keys))
  lay <- layout_network(ug, weight_attr = "w", seed = seed)
  # (not data.table(key = ...): `key` is data.table()'s keying argument)
  pos <- data.table::as.data.table(list(key = keys, x = lay[, 1], y = lay[, 2]))

  nodes <- nodes[pos, on = "key", nomatch = NULL]
  nodes[, fillc := ifelse(as.character(lineage) %in% names(pal), as.character(lineage), "other")]
  nodes[, plabel := ifelse(seq_len(.N) <= label_top_n, label, NA_character_), by = period]
  # Hoisted: inside data.table's [ ], `x` would mean the layout column.
  per_lab <- stats::setNames(x$periods$label, x$periods$period)
  per_levels <- x$periods$label
  nodes[, panel := factor(per_lab[as.character(period)], levels = per_levels)]

  seg <- ed[pos, on = c(from = "key"), nomatch = NULL][, `:=`(x0 = x, y0 = y)]
  seg[, c("x", "y") := NULL]
  seg <- seg[pos, on = c(to = "key"), nomatch = NULL]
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
    ggplot2::geom_point(data = nodes[order(n_citations)],
      ggplot2::aes(x = x, y = y, size = n_citations, fill = fillc),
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
    ggplot2::labs(title = title %||% sprintf("%s cocitation by window",
      if (x$params$level == "authors") "Author" else "Document")) +
    ggplot2::theme_void(base_family = "sans") +
    ggplot2::theme(strip.text = ggplot2::element_text(face = "bold", margin = ggplot2::margin(b = 4)),
                   legend.position = "right",
                   plot.margin = ggplot2::margin(8, 8, 8, 8))
}
