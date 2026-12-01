# Shared, scale-oriented machinery for every "two things that share a third
# thing" network in this package (cocitation, bibliographic coupling,
# co-authorship). All three are the same computation on a long two-column
# table: count, for every unordered pair of `item`s, how many `group`s they
# appear in together.

#' Count co-occurring item pairs within groups
#'
#' @param group,item Equal-length vectors: row `k` says `item[k]` occurs in
#'   `group[k]` (e.g. group = citing document, item = cited work).
#' @param min_weight Drop pairs that co-occur in fewer groups than this.
#' @param normalize `"none"`, `"salton"` (cosine: w / sqrt(n_a * n_b)), or
#'   `"jaccard"` (w / (n_a + n_b - w)), where `n_x` is the number of groups
#'   item `x` occurs in.
#' @param max_group_size Groups with more items than this are dropped before
#'   pairing (`Inf` keeps all). One group of size `k` alone produces
#'   `k * (k - 1) / 2` pairs, so a few very large groups (a 900-reference
#'   review article, a 300-author consortium paper) can dominate memory and
#'   run time while adding little signal.
#'
#' @return A `data.table` with `a`, `b` (item keys, `a < b` in factor-code
#'   order), `weight` (raw co-occurrence count), and, when `normalize` is not
#'   `"none"`, `strength` (the normalized value). Also carries an attribute
#'   `"item_counts"`: a `data.table` of `key`, `n` for every item kept.
#' @keywords internal
#' @noRd
.pair_counts <- function(group, item, min_weight = 1, normalize = "none",
                         max_group_size = Inf) {
  normalize <- match.arg(normalize, c("none", "salton", "jaccard"))

  dt <- unique(data.table::data.table(g = as.character(group), i = as.character(item)))
  dt <- dt[!is.na(g) & !is.na(i) & nzchar(g) & nzchar(i)]

  if (is.finite(max_group_size)) {
    dt[, gsize := .N, by = g]
    dt <- dt[gsize <= max_group_size][, gsize := NULL]
  }

  item_counts <- dt[, list(n = .N), by = list(key = i)]

  # Integer codes make the join and the a < b filter cheap, and let the
  # non-equi join emit each unordered pair exactly once instead of
  # materializing both orderings (and the self-pairs) and filtering after.
  levels <- item_counts$key
  dt[, id := match(i, levels)]
  dt[, g := match(g, unique(g))]
  x <- dt[, list(g, a = id)]
  y <- dt[, list(g, b = id)]

  pairs <- y[x, on = list(g, b > a), nomatch = NULL, allow.cartesian = TRUE,
             list(a = i.a, b = x.b)]
  out <- pairs[, list(weight = .N), by = list(a, b)]
  out <- out[weight >= min_weight]

  if (normalize != "none" && nrow(out) > 0) {
    na <- item_counts$n[out$a]
    nb <- item_counts$n[out$b]
    out[, strength := switch(normalize,
      salton = weight / sqrt(na * nb),
      jaccard = weight / (na + nb - weight)
    )]
  }

  out[, a := levels[a]]
  out[, b := levels[b]]
  data.table::setattr(out, "item_counts", item_counts)
  out
}

# Build an undirected igraph from a .pair_counts() result, keeping every item
# in `keep_items` as a vertex even if it ended up with no edges.
.pairs_to_graph <- function(pairs, keep_items = NULL) {
  verts <- if (!is.null(keep_items)) {
    data.table::data.table(name = unique(keep_items))
  } else {
    data.table::data.table(name = unique(c(pairs$a, pairs$b)))
  }
  if (nrow(verts) == 0) {
    return(igraph::make_empty_graph(directed = FALSE))
  }
  igraph::graph_from_data_frame(pairs, directed = FALSE, vertices = verts)
}

# Copy columns of a vertex table (matched on `key`) onto a graph's vertices.
.attach_vertex_attrs <- function(g, vertices, key_col = "key") {
  if (is.null(vertices) || igraph::vcount(g) == 0) {
    return(g)
  }
  vertices <- data.table::as.data.table(vertices)
  idx <- match(igraph::V(g)$name, vertices[[key_col]])
  for (col in setdiff(names(vertices), key_col)) {
    igraph::vertex_attr(g, col) <- vertices[[col]][idx]
  }
  g
}
