#' Build an undirected author cocitation graph
#'
#' Two authors are co-cited when one source document cites work by both;
#' the edge weight is the number of source documents that do. This is
#' author cocitation analysis (ACA) in the sense of White & Griffith (1981):
#' it maps an author's *intellectual* neighborhood (who gets cited
#' alongside whom) rather than their social one (who writes with whom, see
#' [build_coauthor_graph()]).
#'
#' Cited works are mapped to authors through the `authors` column of
#' `vertices`, so this needs author text on the cited-work rows: the
#' `cited_authors` field of a greylit extraction, or a Dimensions/PubMed
#' record that a citation resolved to. Cited works with no author text are
#' dropped, and a message reports how many (Scopus reference strings, for
#' example, carry no separable author field; see `greylit.ingest.scopus`).
#'
#' @inheritParams build_cocitation_graph
#' @param vertices Vertex table with `key` and `authors` (required here).
#' @param author_scope `"first"` (default; classic ACA, counting a cited work
#'   under its first author only, which is robust to "et al."-truncated
#'   reference lists) or `"all"` (every listed author of a cited work).
#' @param min_citations Only keep authors cited by at least this many
#'   distinct source documents (applied before pairing).
#' @param max_refs_per_doc Ignore source documents citing more than this
#'   many works (default `Inf`).
#' @param max_authors_per_work With `author_scope = "all"`, use at most this
#'   many authors from each cited work (default `10`).
#' @param merge_variants Treat names that differ only in case, periods,
#'   commas, or spacing as one author (`"Smith J."`, `"SMITH J"`,
#'   `"Smith  J"`), displayed under the most frequent spelling. Default `TRUE`.
#'   This is deliberately conservative: it does not merge `"Smith J"` with
#'   `"Smith John"`; use `aliases` (or `greylit.entities` upstream) for that.
#' @param aliases Optional named character vector mapping raw -> canonical
#'   name, applied before `merge_variants`.
#' @param sep Passed to [split_authors()].
#' @param quiet Suppress the coverage message.
#'
#' @return An `igraph` undirected weighted graph among cited authors. Vertex
#'   attributes: `n_citations` (distinct citing documents) and `n_works`
#'   (distinct cited works attributed to the author).
#' @export
build_author_cocitation_graph <- function(edges, vertices,
                                          author_scope = c("first", "all"),
                                          min_weight = 1, min_citations = 1,
                                          normalize = "none",
                                          max_refs_per_doc = Inf,
                                          max_authors_per_work = 10,
                                          merge_variants = TRUE,
                                          aliases = NULL, sep = NULL,
                                          keep_isolates = FALSE, quiet = FALSE) {
  author_scope <- match.arg(author_scope)
  if (is.null(vertices) || !all(c("key", "authors") %in% names(vertices))) {
    stop("Author cocitation needs `vertices` with `key` and `authors` columns.", call. = FALSE)
  }

  edges <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  if (is.finite(max_refs_per_doc)) {
    edges <- edges[, n := .N, by = source_key][n <= max_refs_per_doc][, n := NULL]
  }

  cites <- .cited_authors(edges, vertices, author_scope, max_authors_per_work,
                          merge_variants, aliases, sep, quiet)
  .author_cocitation_from_cites(cites, min_weight, min_citations, normalize, keep_isolates)
}

.author_cocitation_from_cites <- function(cites, min_weight, min_citations,
                                          normalize, keep_isolates) {
  per_author <- cites[, list(
    n_citations = data.table::uniqueN(source_key),
    n_works = data.table::uniqueN(target_key)
  ), by = author]

  if (min_citations > 1) {
    cites <- cites[author %in% per_author[n_citations >= min_citations, author]]
  }

  pairs <- .pair_counts(cites$source_key, cites$author,
    min_weight = min_weight, normalize = normalize
  )
  kept <- attr(pairs, "item_counts")$key

  g <- .pairs_to_graph(pairs, if (keep_isolates) kept else NULL)
  if (igraph::vcount(g) > 0) {
    idx <- match(igraph::V(g)$name, per_author$author)
    igraph::V(g)$n_citations <- per_author$n_citations[idx]
    igraph::V(g)$n_works <- per_author$n_works[idx]
  }
  g
}

# (source_key, target_key, author) rows: one per citing document x cited
# work x attributed author.
.cited_authors <- function(edges, vertices, author_scope, max_authors_per_work,
                           merge_variants, aliases, sep, quiet) {
  e <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  v <- data.table::as.data.table(vertices)
  cited_keys <- unique(e$target_key)
  v <- v[key %in% cited_keys]

  at <- author_table(v$key, v$authors, aliases = aliases, sep = sep)
  at <- if (author_scope == "first") at[position == 1L] else at[position <= max_authors_per_work]

  if (merge_variants && nrow(at) > 0) {
    at[, norm := .name_key(author)]
    # Most frequent spelling wins; on a tie prefer one that isn't ALL CAPS.
    display <- at[, list(n = .N), by = list(norm, author)]
    display <- display[order(norm, -n, author == toupper(author), author)]
    display <- display[, list(display = author[1]), by = norm]
    at[display, author := i.display, on = "norm"]
    at[, norm := NULL]
    at <- unique(at, by = c("doc", "author"))
  }

  if (!quiet) {
    n_missing <- length(setdiff(cited_keys, at$doc))
    if (n_missing > 0) {
      message(sprintf(
        "Author cocitation: %s of %s cited works (%.0f%%) have no author text and were left out.",
        format(n_missing, big.mark = ","), format(length(cited_keys), big.mark = ","),
        100 * n_missing / length(cited_keys)
      ))
    }
  }

  out <- e[at[, list(target_key = doc, author)], on = "target_key", nomatch = NULL,
           allow.cartesian = TRUE]
  unique(out, by = c("source_key", "author", "target_key"))
}

# Case/punctuation/spacing-insensitive comparison key for a name.
.name_key <- function(x) {
  x <- tolower(x)
  x <- gsub("[.,]", " ", x)
  gsub("\\s+", " ", trimws(x))
}
