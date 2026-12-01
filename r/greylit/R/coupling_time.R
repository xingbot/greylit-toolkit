#' Bibliographic coupling over time windows
#'
#' Builds a bibliographic-coupling network (citing documents linked by the
#' references they share; see [build_coupling_graph()]) for each time window,
#' detects clusters (research fronts), and tracks how they persist, split,
#' merge, emerge, and dissolve, with the same windowing, lineage, and
#' plotting machinery as [cocitation_over_time()].
#'
#' **Why clusters are matched by reference profile.** In a coupling network
#' the nodes are the citing documents, and each document has one year, so
#' with non-overlapping windows no node appears in two windows and there is
#' nothing to match by node overlap. Instead each cluster is described by its
#' *reference profile*, meaning which works its members cite and how often,
#' and clusters in consecutive windows are compared by cosine similarity of
#' those profiles (`match_on = "references"`, the default). This is the
#' usual way to follow a research front: the documents change every year,
#' but a front that keeps drawing on the same intellectual base is the same
#' front.
#'
#' A profile records what is *distinctive* about a cluster, not just what
#' it cites: each reference's weight is its over-representation,
#' `max(0, share of the cluster citing it - share of the whole window citing
#' it)`, counting references cited by at least two members. A reference
#' every document cites (a landmark report, a standard methods paper) has
#' weight 0, and arbitrary clusters drawn from the same citing behavior have
#' near-zero, unrelated profiles, so they do not chain into false lineages.
#' Pairs at or above `match_threshold` are matches.
#'
#' With sliding (`step < window`) or `cumulative` windows documents do
#' recur, and `match_on = "nodes"` (shared-document Jaccard, as in
#' cocitation) becomes available as an alternative.
#'
#' Clusters and lineages are named after their most-cited references, not
#' their member documents: a front is better described by what it builds on.
#'
#' @inheritParams cocitation_over_time
#' @inheritParams build_coupling_graph
#' @param vertices Vertex table with `key` and `year` (for the citing
#'   documents) and, for labels, `authors`/`title`.
#' @param match_on `"references"` (default) or `"nodes"`; see Details.
#' @param match_threshold Minimum similarity for a match (cosine for
#'   `"references"`, Jaccard for `"nodes"`). Default `0.3`.
#' @param min_weight Minimum shared references for a coupling edge.
#' @param max_citing_share Within each window, references cited by more than
#'   this share of the window's documents are left out of the coupling
#'   *links* (default `0.1`). Such a reference links nearly every pair of
#'   documents, so it carries no information about fronts while making the
#'   network quadratically dense (a reference cited by 3,000 documents alone
#'   contributes 4.5 million links). It still counts in the profiles, where
#'   the over-representation weighting handles it. References cited by 50 or
#'   fewer documents are never excluded this way, so small corpora are
#'   unaffected. `1` keeps everything.
#' @param max_edges Per-window cap on coupling edges; above it `min_weight`
#'   is raised for that window (recorded in `$periods`).
#'
#' @return An object of class `c("greylit_coupling_time",
#'   "greylit_network_time")` with the same tables as
#'   [cocitation_over_time()] (nodes are citing documents, sized by
#'   `n_references`; clusters carry `total_references` and
#'   `top_references`), plus `profiles`: one row per window, cluster, and
#'   cited work cited by at least two members (`n` = member documents
#'   citing it, `w` = its over-representation, used for matching and
#'   naming). `$periods` records the per-window `max_citing_per_ref`
#'   actually applied.
#' @export
coupling_over_time <- function(edges, vertices,
                               window = 5, step = NULL, breaks = NULL,
                               cumulative = FALSE, year_range = NULL,
                               match_on = c("references", "nodes"),
                               match_threshold = 0.3, min_cluster_size = 3,
                               min_modularity_excess = 0.1, null_model = TRUE,
                               min_weight = 1, normalize = "salton",
                               max_citing_per_ref = Inf, max_citing_share = 0.1,
                               max_edges = 1e6,
                               community_method = c("louvain", "leiden", "walktrap"),
                               resolution = 1, seed = 1) {
  match_on <- match.arg(match_on)
  community_method <- match.arg(community_method)
  v <- data.table::as.data.table(vertices)
  if (!all(c("key", "year") %in% names(v))) {
    stop("`vertices` needs `key` and `year` columns to place documents in time.", call. = FALSE)
  }

  e <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  src <- unique(e$source_key)
  unit_years <- stats::setNames(suppressWarnings(as.integer(v$year[match(src, v$key)])), src)
  weight_attr <- if (normalize == "none") "weight" else "strength"

  build_window <- function(keys, shuffle = FALSE) {
    ep <- e[source_key %in% keys]
    if (shuffle) ep <- .shuffle_bipartite(ep)
    n_docs <- data.table::uniqueN(ep$source_key)
    # The share cap only bites where the pair count could actually blow up
    # (more than 50 citers, i.e. > 1,225 links from one reference).
    cap <- min(max_citing_per_ref, max(50, floor(max_citing_share * n_docs)))
    g <- build_coupling_graph(ep, min_weight = min_weight, normalize = normalize,
                              max_citing_per_ref = cap)
    capped <- .cap_edges(g, min_weight, max_edges, "Bibliographic coupling", quiet = TRUE)
    g <- capped$graph
    if (igraph::vcount(g) > 0) {
      g <- add_metrics(g, metrics = c("degree", "strength", "pagerank", "community"),
                       community_method = community_method, resolution = resolution,
                       weight_attr = weight_attr, seed = seed)
    }
    profile <- function(members) {
      m <- ep[members, on = c(source_key = "key"), nomatch = NULL]
      size <- members[, list(n_c = .N), by = community]
      pr <- m[, list(n = .N), by = list(community, item = target_key)][n >= 2]
      df <- ep[, list(df = .N), by = list(item = target_key)]
      pr[size, n_c := i.n_c, on = "community"]
      pr[df, df := i.df, on = "item"]
      pr[, w := pmax(0, n / n_c - df / n_docs)]
      pr[, c("n_c", "df") := NULL]
      pr[]
    }
    list(graph = g, profile = profile,
         extras = list(min_weight = capped$min_weight, max_citing_per_ref = as.integer(cap)))
  }

  .network_over_time(
    type = "coupling", unit_years = unit_years, unit_noun = "citing docs",
    build_window = build_window,
    labels_fun = function(keys) .global_labels(keys, v, "documents"),
    size_col = "n_references", rank_col = "strength", match_on = match_on,
    window = window, step = step, breaks = breaks, cumulative = cumulative,
    year_range = year_range, match_threshold = match_threshold,
    min_cluster_size = min_cluster_size,
    min_modularity_excess = min_modularity_excess, null_model = null_model, seed = seed,
    params = list(min_weight = min_weight, normalize = normalize,
                  max_citing_share = max_citing_share,
                  community_method = community_method, resolution = resolution)
  )
}

#' Co-authorship over time windows
#'
#' Builds a co-authorship network (see [build_coauthor_graph()]) from the
#' documents published in each time window, detects collaboration clusters,
#' and tracks how they persist, split, merge, emerge, and dissolve, with the
#' same windowing, lineage, and plotting machinery as
#' [cocitation_over_time()]. Authors recur across windows, so clusters are
#' matched by Jaccard similarity over the authors present in both windows.
#'
#' @inheritParams cocitation_over_time
#' @inheritParams build_coauthor_graph
#' @param vertices Vertex table with `key`, `year`, and `authors` (and
#'   `kind`, used by `kinds`).
#' @param max_edges Per-window cap on co-authorship edges; above it
#'   `min_weight` is raised for that window (recorded in `$periods`).
#'
#' @return An object of class `c("greylit_coauthorship_time",
#'   "greylit_network_time")` with the same tables as
#'   [cocitation_over_time()]; nodes are authors, sized by `n_docs` (documents
#'   in the window), and clusters carry `total_docs`.
#' @export
coauthorship_over_time <- function(vertices, kinds = "corpus",
                                   window = 5, step = NULL, breaks = NULL,
                                   cumulative = FALSE, year_range = NULL,
                                   match_threshold = 0.3, min_cluster_size = 3,
                                   min_modularity_excess = 0.1, null_model = TRUE,
                                   min_weight = 1, min_docs = 1,
                                   max_authors_per_doc = 50, aliases = NULL,
                                   normalize = "none", max_edges = 1e6,
                                   community_method = c("louvain", "leiden", "walktrap"),
                                   resolution = 1, seed = 1) {
  community_method <- match.arg(community_method)
  v <- data.table::as.data.table(vertices)
  if (!all(c("key", "year", "authors") %in% names(v))) {
    stop("`vertices` needs `key`, `year`, and `authors` columns.", call. = FALSE)
  }
  if (!is.null(kinds) && "kind" %in% names(v)) v <- v[kind %in% kinds]
  v <- v[!is.na(authors) & nzchar(authors)]
  unit_years <- stats::setNames(suppressWarnings(as.integer(v$year)), v$key)
  weight_attr <- if (normalize == "none") "weight" else "strength"

  build_window <- function(keys, shuffle = FALSE) {
    vw <- v[key %in% keys]
    al <- aliases
    if (shuffle) {
      # Null model: same documents and author-list lengths, same authors and
      # paper counts, but authors reassigned to documents at random.
      at <- author_table(vw$key, vw$authors, aliases = aliases)
      at[, author := sample(author)]
      vw <- at[, list(authors = paste(author, collapse = "; ")), by = list(key = doc)]
      al <- NULL
    }
    g <- build_coauthor_graph(vw, kinds = NULL, min_weight = min_weight,
                              min_docs = min_docs, max_authors_per_doc = max_authors_per_doc,
                              aliases = al, normalize = normalize, keep_isolates = FALSE)
    capped <- .cap_edges(g, min_weight, max_edges, "Co-authorship", quiet = TRUE)
    g <- capped$graph
    if (igraph::vcount(g) > 0) {
      g <- add_metrics(g, metrics = c("degree", "strength", "pagerank", "community"),
                       community_method = community_method, resolution = resolution,
                       weight_attr = weight_attr, seed = seed)
    }
    list(graph = g, extras = list(min_weight = capped$min_weight))
  }

  .network_over_time(
    type = "coauthorship", unit_years = unit_years, unit_noun = "docs",
    build_window = build_window,
    labels_fun = function(keys) stats::setNames(keys, keys),
    size_col = "n_docs", rank_col = "n_docs", match_on = "nodes",
    window = window, step = step, breaks = breaks, cumulative = cumulative,
    year_range = year_range, match_threshold = match_threshold,
    min_cluster_size = min_cluster_size,
    min_modularity_excess = min_modularity_excess, null_model = null_model, seed = seed,
    params = list(min_weight = min_weight, min_docs = min_docs, normalize = normalize,
                  community_method = community_method, resolution = resolution)
  )
}
