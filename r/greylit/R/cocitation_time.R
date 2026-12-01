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
#' @param null_model,min_modularity_excess Guard against tracking clusters
#'   that are artifacts. With `null_model = TRUE` (default), each window is
#'   rebuilt once from shuffled data (citing documents and cited works
#'   reassigned at random, every document's reference count and every
#'   work's citation count kept; for co-authorship, authors reassigned to
#'   documents) and its modularity recorded as `modularity_null`. A window
#'   whose `modularity_excess` (observed minus null) is below
#'   `min_modularity_excess` (default `0.1`) has no cluster structure beyond
#'   what its size and degree distribution produce by chance: its clusters
#'   stay in the tables but are not tracked, and a message names it. A raw
#'   modularity cutoff can't do this job, because large sparse random
#'   networks reach Q of 0.2 or more. For reference, on synthetic data
#'   random citing gives an excess near 0 and clearly separated fronts
#'   +0.3 or more. The null model roughly doubles run time;
#'   `null_model = FALSE` compares raw modularity against the threshold
#'   instead. `-Inf` tracks everything.
#' @param min_citations,min_weight,max_nodes,max_edges Applied *per window*
#'   (the scale-safety adjustments are made per window and recorded in
#'   `$periods`). `min_citations` defaults to `2`, the same as
#'   [cocitation_analysis()]; with short windows on a small corpus consider
#'   `1`.
#'
#' @return An object of class `c("greylit_cocitation_time",
#'   "greylit_network_time")`, a list of `data.table`s:
#'   - `periods`: one row per window (`period`, `label`, `start`, `end`,
#'     `n_docs` (citing documents), `n_nodes`, `n_edges`, `n_clusters`, and
#'     the `min_citations`/`min_weight` actually used);
#'   - `nodes`: one row per node per window (`period`, `key`, `label`,
#'     `n_citations`, `community`, `lineage`, `degree`, `strength`,
#'     `pagerank`);
#'   - `edges`: one row per edge per window (`period`, `from`, `to`,
#'     `weight`, `strength`);
#'   - `clusters`: one row per cluster per window (`period`, `community`,
#'     `lineage`, `n_nodes`, `total_citations`, `top_members`, `event`);
#'   - `transitions`: matched cluster pairs between consecutive windows
#'     (`from_period`, `from_community`, `to_period`, `to_community`,
#'     `n_shared`, `similarity` (the Jaccard value), `kind`,
#'     `from_lineage`, `to_lineage`; `a_width`/`b_width` are ribbon widths
#'     for the flow plot);
#'   - `lineages`: one row per lineage (`lineage`, `name`, `first_period`,
#'     `last_period`, `n_periods`, `peak_nodes`, `top_members`);
#'   - `params`: settings used.
#'
#'   `plot()` draws a flow diagram of lineages over time (`type = "flow"`) or
#'   one network panel per window on a shared layout (`type = "panels"`;
#'   see [plot.greylit_network_time()]); [period_graph()] returns one window
#'   as a styled `igraph`. See also [coupling_over_time()] and
#'   [coauthorship_over_time()], which share this machinery.
#' @export
cocitation_over_time <- function(edges, vertices,
                                 level = c("documents", "authors"),
                                 window = 5, step = NULL, breaks = NULL,
                                 cumulative = FALSE, year_range = NULL,
                                 match_threshold = 0.3, min_cluster_size = 3,
                                 min_modularity_excess = 0.1, null_model = TRUE,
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
  src <- unique(e$source_key)
  unit_years <- stats::setNames(suppressWarnings(as.integer(v$year[match(src, v$key)])), src)

  build_window <- function(keys, shuffle = FALSE) {
    ep <- e[source_key %in% keys]
    if (shuffle) ep <- .shuffle_bipartite(ep)
    net <- .cocitation_network(ep, vertices, level, author_scope,
      min_citations, min_weight, normalize, max_refs_per_doc, max_nodes, max_edges,
      community_method, resolution, aliases, merge_variants, sep, seed, quiet = TRUE
    )
    list(graph = net$graph,
         extras = list(min_citations = net$min_citations, min_weight = net$min_weight))
  }

  .network_over_time(
    type = "cocitation", unit_years = unit_years, unit_noun = "citing docs",
    build_window = build_window,
    labels_fun = function(keys) .global_labels(keys, v, level),
    size_col = "n_citations", rank_col = "n_citations", match_on = "nodes",
    window = window, step = step, breaks = breaks, cumulative = cumulative,
    year_range = year_range, match_threshold = match_threshold,
    min_cluster_size = min_cluster_size,
    min_modularity_excess = min_modularity_excess, null_model = null_model, seed = seed,
    params = list(
      level = level, author_scope = if (level == "authors") author_scope,
      min_citations = min_citations, min_weight = min_weight,
      normalize = normalize, community_method = community_method,
      resolution = resolution
    )
  )
}

# Null model for a window: reassign cited works to citing documents at
# random, keeping each document's reference count and each work's citation
# count (up to the few duplicate pairs a permutation creates).
.shuffle_bipartite <- function(ep) {
  unique(data.table::data.table(source_key = ep$source_key, target_key = sample(ep$target_key)))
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
