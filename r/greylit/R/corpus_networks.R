#' Read the network tables exported from a greylit corpus
#'
#' Reads what `greylit corpus export-network` writes: `works`,
#' `citation_edges`, `versions`, and (when author identities were resolved)
#' `authorships` and `persons`. Tables keyed on stable IDs (`doc_id`,
#' `person_id`), never name strings. Parquet is used when present.
#'
#' @inheritParams read_greylit_tables
#' @return A list of `data.table`s: `works`, `edges`, `versions`, and, if
#'   present, `authorships` and `persons`.
#' @export
read_greylit_corpus <- function(dir, format = c("auto", "parquet", "csv")) {
  format <- match.arg(format)
  get <- function(name, required = TRUE) {
    stem <- file.path(dir, name)
    if (!required && !file.exists(paste0(stem, ".csv")) && !file.exists(paste0(stem, ".parquet"))) {
      return(NULL)
    }
    .read_one_table(stem, format)
  }
  out <- list(works = get("works"), edges = get("citation_edges"), versions = get("versions", FALSE),
              authorships = get("authorships", FALSE), persons = get("persons", FALSE))
  out[!vapply(out, is.null, logical(1))]
}

#' Collapse preprints onto their published versions
#'
#' A preprint and the journal article it became are separate documents (each
#' accrues its own citations), but for citation and co-citation structure
#' they are one work. This rewrites every `preprint_id` to its
#' `published_id` in the edge table's `source_key` and `target_key`, drops
#' the self-loops that creates, and de-duplicates. Ambiguous pairs (a
#' preprint with several published namesakes) are left alone.
#'
#' @param edges A `data.frame` with `source_key` and `target_key`.
#' @param versions The `versions` table (`preprint_id`, `published_id`,
#'   `ambiguous`).
#' @return The rewritten edges as a `data.table`, with attribute
#'   `"collapsed"` = number of preprint IDs rewritten.
#' @export
collapse_versions <- function(edges, versions) {
  e <- data.table::copy(data.table::as.data.table(edges))
  if (is.null(versions) || nrow(versions) == 0) {
    data.table::setattr(e, "collapsed", 0L)
    return(e)
  }
  v <- data.table::as.data.table(versions)
  if ("ambiguous" %in% names(v)) v <- v[!as.logical(ambiguous)]
  map <- stats::setNames(as.character(v$published_id), as.character(v$preprint_id))
  hit <- function(x) ifelse(x %in% names(map), map[x], x)
  n <- sum(e$source_key %in% names(map)) + sum(e$target_key %in% names(map))
  e[, source_key := hit(source_key)]
  e[, target_key := hit(target_key)]
  e <- unique(e[source_key != target_key], by = c("source_key", "target_key"))
  data.table::setattr(e, "collapsed", as.integer(n))
  e
}

#' Co-authorship graph over resolved person IDs
#'
#' Like [build_coauthor_graph()], but from the `authorships` table
#' (`doc_id`, `person_id`, `year`), so authors are durable identities
#' (ORCID / OpenAlex / Dimensions-backed persons) rather than name strings.
#'
#' @param authorships The `authorships` table.
#' @param persons Optional `persons` table; its columns become vertex
#'   attributes (e.g. `in_roster`, `funded_since`).
#' @param years Optional `c(from, to)`: only documents published in these
#'   years.
#' @inheritParams build_coauthor_graph
#' @return An undirected weighted `igraph` (vertex names are `person_id`s,
#'   with `n_docs`).
#' @export
build_coauthor_graph_ids <- function(authorships, persons = NULL, years = NULL, min_weight = 1,
                                     max_authors_per_doc = 50, normalize = "none", keep_isolates = TRUE) {
  a <- data.table::as.data.table(authorships)
  if (!is.null(years)) a <- a[!is.na(year) & year >= years[1] & year <= years[2]]
  pairs <- .pair_counts(a$doc_id, a$person_id, min_weight = min_weight, normalize = normalize,
                        max_group_size = max_authors_per_doc)
  counts <- attr(pairs, "item_counts")
  g <- .pairs_to_graph(pairs, if (keep_isolates) counts$key else NULL)
  if (igraph::vcount(g) > 0) {
    igraph::V(g)$n_docs <- counts$n[match(igraph::V(g)$name, counts$key)]
  }
  if (!is.null(persons)) g <- .attach_vertex_attrs(g, persons, key_col = "person_id")
  g
}

# -- incremental co-occurrence networks ------------------------------------------------

#' Incrementally maintained co-occurrence counts
#'
#' Co-citation, coupling and co-authorship weights are sums over groups
#' (citing documents, cited works, documents), so a growing corpus does not
#' need recounting: the counts of new groups are simply added. A
#' `pair_state` holds the counts, the per-item totals the normalized
#' strengths need, and the IDs of groups already counted, so adding the same
#' group twice is refused rather than double-counted.
#'
#' `pair_state()` starts a state, `pair_state_add()` adds groups,
#' `pair_state_graph()` builds the current `igraph`. The graph is identical
#' to building from all the data at once.
#'
#' @param group,item Equal-length vectors: `item[k]` occurs in `group[k]`
#'   (e.g. `doc_id` and `person_id` for co-authorship; `source_key` and
#'   `target_key` for co-citation).
#' @param max_group_size Groups larger than this are skipped (and
#'   remembered, so later additions stay consistent).
#' @return A `greylit_pair_state` (`pair_state`, `pair_state_add`), or an
#'   `igraph` (`pair_state_graph`).
#' @export
pair_state <- function(group = character(0), item = character(0), max_group_size = Inf) {
  st <- structure(list(
    pairs = data.table::data.table(a = character(0), b = character(0), weight = integer(0)),
    items = data.table::as.data.table(list(key = character(0), n = integer(0))),
    groups = character(0), skipped = character(0), max_group_size = max_group_size
  ), class = "greylit_pair_state")
  if (length(group)) st <- pair_state_add(st, group, item)
  st
}

#' @rdname pair_state
#' @param state A `greylit_pair_state`.
#' @param on_duplicate What to do with groups already counted: `"skip"`
#'   (default, with a warning) or `"error"`. Changing an existing group's
#'   items needs a rebuild: counts cannot be subtracted reliably.
#' @export
pair_state_add <- function(state, group, item, on_duplicate = c("skip", "error")) {
  on_duplicate <- match.arg(on_duplicate)
  dt <- unique(data.table::data.table(g = as.character(group), i = as.character(item)))
  dt <- dt[!is.na(g) & !is.na(i) & nzchar(g) & nzchar(i)]
  dup <- intersect(unique(dt$g), c(state$groups, state$skipped))
  if (length(dup)) {
    msg <- sprintf("%d group(s) already counted (e.g. %s)", length(dup), dup[1])
    if (on_duplicate == "error") stop(msg, call. = FALSE)
    warning(msg, "; skipped.", call. = FALSE)
    dt <- dt[!g %in% dup]
  }
  if (is.finite(state$max_group_size)) {
    sizes <- dt[, list(s = .N), by = g]
    big <- sizes[s > state$max_group_size, g]
    state$skipped <- c(state$skipped, big)
    dt <- dt[!g %in% big]
  }
  if (nrow(dt) == 0) return(state)
  new_pairs <- .pair_counts(dt$g, dt$i)[, list(a = pmin(a, b), b = pmax(a, b), weight)]
  pairs <- data.table::rbindlist(list(state$pairs, new_pairs))[, list(weight = sum(weight)), by = list(a, b)]
  new_items <- dt[, list(n = .N), by = list(key = i)]
  items <- data.table::rbindlist(list(state$items, new_items))[, list(n = sum(n)), by = key]
  state$pairs <- pairs
  state$items <- items
  state$groups <- c(state$groups, unique(dt$g))
  state
}

#' @rdname pair_state
#' @param min_weight,normalize,keep_isolates As in [build_cocitation_graph()].
#' @export
pair_state_graph <- function(state, min_weight = 1, normalize = c("none", "salton", "jaccard"),
                             keep_isolates = FALSE) {
  normalize <- match.arg(normalize)
  p <- data.table::copy(state$pairs)[weight >= min_weight]
  if (normalize != "none" && nrow(p)) {
    na <- state$items$n[match(p$a, state$items$key)]
    nb <- state$items$n[match(p$b, state$items$key)]
    p[, strength := if (normalize == "salton") weight / sqrt(na * nb) else weight / (na + nb - weight)]
  }
  g <- .pairs_to_graph(p, if (keep_isolates) state$items$key else NULL)
  if (igraph::vcount(g)) igraph::V(g)$n <- state$items$n[match(igraph::V(g)$name, state$items$key)]
  g
}

#' @export
print.greylit_pair_state <- function(x, ...) {
  cat(sprintf("<greylit pair_state: %s groups, %s items, %s pairs%s>\n",
              format(length(x$groups), big.mark = ","), format(nrow(x$items), big.mark = ","),
              format(nrow(x$pairs), big.mark = ","),
              if (length(x$skipped)) sprintf(", %d oversized groups skipped", length(x$skipped)) else ""))
  invisible(x)
}

# -- structural position (memo test B.4) -------------------------------------------------

#' Structural position of a group of people, per time window
#'
#' For each window, builds the co-authorship network of that window's
#' documents, computes each person's centrality, converts it to a
#' within-window percentile rank (so windows of different size compare),
#' and contrasts people in the group (e.g. the funded-network roster) with
#' everyone else. A permutation test (shuffling group labels among the
#' window's people) gives a p-value for the difference in mean percentile
#' rank. Comparing a pre-trigger window with a post-trigger one is the
#' memo's structural co-production test (B.4).
#'
#' @param authorships The `authorships` table (`doc_id`, `person_id`, `year`).
#' @param persons The `persons` table, with the grouping column.
#' @param windows A `data.frame` with `window`, `start`, `end` (years, or ISO
#'   dates whose year is used), e.g. from `greylit events build`.
#' @param group_col Logical column of `persons` defining the group
#'   (default `"in_roster"`).
#' @param metrics Any of `"degree"`, `"strength"`, `"betweenness"`,
#'   `"eigenvector"`.
#' @param n_perm Permutations per window and metric (`0` to skip).
#' @param max_authors_per_doc Passed to [build_coauthor_graph_ids()].
#' @param seed Random seed for the permutations.
#' @return A list: `person` (one row per person x window x metric:
#'   value, percentile, in_group) and `summary` (per window x metric: group
#'   sizes, mean percentile in and out of the group, difference, and
#'   permutation p-value).
#' @export
structural_position <- function(authorships, persons, windows, group_col = "in_roster",
                                metrics = c("betweenness", "eigenvector"), n_perm = 1000,
                                max_authors_per_doc = 50, seed = 1) {
  p <- data.table::as.data.table(persons)
  if (!group_col %in% names(p)) stop("persons has no column '", group_col, "'.", call. = FALSE)
  # igraph's eigenvector centrality also draws on R's RNG: keep the caller's
  # stream untouched for the whole computation.
  old_seed <- if (exists(".Random.seed", envir = globalenv())) get(".Random.seed", envir = globalenv()) else NULL
  on.exit(if (is.null(old_seed)) suppressWarnings(rm(".Random.seed", envir = globalenv()))
          else assign(".Random.seed", old_seed, envir = globalenv()))
  set.seed(seed)
  grp <- stats::setNames(as.logical(p[[group_col]]), p$person_id)
  w <- data.table::as.data.table(windows)
  yr <- function(x) as.integer(substr(as.character(x), 1, 4))
  person_rows <- list()
  summary_rows <- list()
  for (k in seq_len(nrow(w))) {
    g <- build_coauthor_graph_ids(authorships, years = c(yr(w$start[k]), yr(w$end[k])),
                                  max_authors_per_doc = max_authors_per_doc, keep_isolates = TRUE)
    if (igraph::vcount(g) == 0) next
    ids <- igraph::V(g)$name
    in_g <- grp[ids]
    in_g[is.na(in_g)] <- FALSE
    for (m in metrics) {
      val <- .centrality(g, m)
      pct <- (rank(val, ties.method = "average") - 1) / max(1, length(val) - 1)
      person_rows[[length(person_rows) + 1]] <- data.table::data.table(
        window = w$window[k], person_id = ids, metric = m, value = val, percentile = pct, in_group = in_g)
      obs <- mean(pct[in_g]) - mean(pct[!in_g])
      p_val <- NA_real_
      if (n_perm > 0 && sum(in_g) > 0 && sum(!in_g) > 0) {
        perm <- replicate(n_perm, {
          s <- sample(in_g)
          mean(pct[s]) - mean(pct[!s])
        })
        p_val <- (1 + sum(abs(perm) >= abs(obs))) / (n_perm + 1)
      }
      summary_rows[[length(summary_rows) + 1]] <- data.table::data.table(
        window = w$window[k], metric = m, n_people = length(ids), n_in_group = sum(in_g),
        mean_pct_in_group = if (any(in_g)) mean(pct[in_g]) else NA_real_,
        mean_pct_others = mean(pct[!in_g]), difference = obs, p_value = p_val)
    }
  }
  list(person = data.table::rbindlist(person_rows), summary = data.table::rbindlist(summary_rows))
}

.centrality <- function(g, metric) {
  w <- if ("weight" %in% igraph::edge_attr_names(g)) igraph::E(g)$weight else NULL
  switch(metric,
    degree = igraph::degree(g),
    strength = igraph::strength(g, weights = w),
    betweenness = igraph::betweenness(g, weights = if (is.null(w)) NULL else 1 / w, normalized = TRUE),
    eigenvector = if (igraph::ecount(g)) igraph::eigen_centrality(g, weights = w)$vector else rep(0, igraph::vcount(g)),
    stop("Unknown metric: ", metric, call. = FALSE)
  )
}
