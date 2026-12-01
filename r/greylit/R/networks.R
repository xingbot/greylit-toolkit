#' Build an undirected bibliographic-coupling graph
#'
#' Two *citing* documents are connected if they cite at least one work in
#' common; the edge weight is how many cited works they share. This is the
#' mirror image of [build_cocitation_graph()] (same vectorized pair counter,
#' grouped by cited work instead of by citing document), and is usually the
#' better map of a *current* research front: cocitation clusters what the
#' field treats as its foundations, coupling clusters the documents that are
#' building on the same foundations right now.
#'
#' @inheritParams build_cocitation_graph
#' @param max_citing_per_ref Ignore cited works cited by more than this many
#'   source documents (default `Inf`). A reference everyone cites (a
#'   foundational report, a standard methods paper) couples every document to
#'   every other one and mostly adds noise and pairs.
#' @param keep_isolates Keep citing documents with no remaining coupling
#'   edges as isolated vertices (default `FALSE`).
#'
#' @return An `igraph` undirected weighted graph among citing documents. Each
#'   vertex carries `n_references` (distinct works it cites) plus any
#'   `vertices` columns.
#' @export
build_coupling_graph <- function(edges, vertices = NULL, min_weight = 1,
                                 normalize = "none", max_citing_per_ref = Inf,
                                 keep_isolates = FALSE) {
  dt <- unique(data.table::as.data.table(edges)[, list(source_key, target_key)])
  refs <- dt[, list(n = .N), by = list(key = source_key)]

  pairs <- .pair_counts(dt$target_key, dt$source_key,
    min_weight = min_weight, normalize = normalize,
    max_group_size = max_citing_per_ref
  )
  kept <- attr(pairs, "item_counts")$key

  g <- .pairs_to_graph(pairs, if (keep_isolates) kept else NULL)
  if (igraph::vcount(g) > 0) {
    igraph::V(g)$n_references <- refs$n[match(igraph::V(g)$name, refs$key)]
  }
  .attach_vertex_attrs(g, vertices)
}

#' Build an undirected co-authorship graph
#'
#' Authors are connected if they appear together on at least one document;
#' the edge weight is the number of documents they share. Author strings are
#' split with [split_authors()] (the same delimiter rules as the Python
#' package's `greylit.entities.split_author_string`), so names are matched
#' exactly as written after whitespace cleanup. For variant spellings ("Smith
#' J" vs "Smith James"), resolve them upstream with `greylit.entities` or pass
#' an `aliases` lookup here.
#'
#' @param vertices The vertex table from [read_greylit_tables()] (needs `key`
#'   and `authors`; `kind` is used by `kinds`).
#' @param kinds Which vertex `kind`s to draw authors from (default
#'   `"corpus"`). External stubs carry whatever author text a reference list
#'   printed, which is often abbreviated or "et al."-truncated; include
#'   `"external"` only if you want those too. `NULL` uses every row.
#' @param min_weight Drop author pairs sharing fewer documents than this.
#' @param min_docs Only keep authors on at least this many documents (applied
#'   before pairing, so it also speeds things up).
#' @param max_authors_per_doc Skip documents with more authors than this
#'   (default `50`) — large consortium papers otherwise add a complete graph
#'   of hundreds of nodes that drowns out everything else.
#' @param aliases Optional named character vector mapping raw name -> canonical
#'   name (e.g. built from a `greylit merge` workbook's `people` sheet).
#' @param normalize As in [build_cocitation_graph()].
#' @param keep_isolates Keep authors with no co-authors as isolated vertices
#'   (default `TRUE`: a sole author is still part of the field).
#'
#' @return An `igraph` undirected weighted graph among authors, with vertex
#'   attribute `n_docs`.
#' @export
build_coauthor_graph <- function(vertices, kinds = "corpus", min_weight = 1,
                                 min_docs = 1, max_authors_per_doc = 50,
                                 aliases = NULL, normalize = "none",
                                 keep_isolates = TRUE) {
  v <- data.table::as.data.table(vertices)
  if (!"authors" %in% names(v)) {
    stop("`vertices` needs an `authors` column.", call. = FALSE)
  }
  if (!is.null(kinds) && "kind" %in% names(v)) {
    v <- v[kind %in% kinds]
  }

  long <- author_table(v$key, v$authors, aliases = aliases)

  if (min_docs > 1) {
    keep <- long[, list(n = data.table::uniqueN(doc)), by = author][n >= min_docs, author]
    long <- long[author %in% keep]
  }

  pairs <- .pair_counts(long$doc, long$author,
    min_weight = min_weight, normalize = normalize,
    max_group_size = max_authors_per_doc
  )
  counts <- attr(pairs, "item_counts")

  g <- .pairs_to_graph(pairs, if (keep_isolates) counts$key else NULL)
  if (igraph::vcount(g) > 0) {
    igraph::V(g)$n_docs <- counts$n[match(igraph::V(g)$name, counts$key)]
  }
  g
}

#' Split raw author strings into individual names
#'
#' Mirrors `greylit.entities.split_author_string` on the Python side: drops
#' "et al.", then splits on `;`, on `, ` followed by a capital letter, on
#' `&`, and on ` and `. This suits the "Surname Initials, Surname Initials"
#' shape PubMed and Dimensions export. It will wrongly split an inverted
#' "Surname, Given" list (e.g. `"Smith, John; Lee, Ann"`) at the comma; if
#' your source uses that shape, pass `sep = ";"` to split on semicolons only.
#'
#' @param x Character vector of raw author strings.
#' @param sep Optional regular expression to split on instead of the default
#'   rules.
#'
#' @return A list of character vectors, one per element of `x`.
#' @export
split_authors <- function(x, sep = NULL) {
  x <- as.character(x)
  x[is.na(x)] <- ""
  x <- gsub("\\bet al\\.?", "", x, ignore.case = TRUE, perl = TRUE)
  x <- gsub("^[[:space:].]+|[[:space:].]+$", "", x, perl = TRUE)
  pattern <- if (is.null(sep)) {
    "\\s*(?:;|,\\s+(?=[A-Z])|,\\s*&\\s*|\\s+and\\s+|\\s*&\\s*)\\s*"
  } else {
    sep
  }
  parts <- strsplit(x, pattern, perl = TRUE)
  lapply(parts, function(p) {
    p <- gsub("\\s+", " ", trimws(p))
    p[nzchar(p)]
  })
}

#' Long (document, author, position) table from raw author strings
#'
#' The tidy shape behind [build_coauthor_graph()], exposed because it is also
#' what you want for author-level counts, first-author analyses, or joining
#' to an affiliation table.
#'
#' @param keys Document keys.
#' @param authors Raw author strings, parallel to `keys`.
#' @param aliases Optional named character vector mapping raw -> canonical
#'   name.
#' @param sep Passed to [split_authors()].
#'
#' @return A `data.table` with `doc`, `author`, `position` (1 = first author).
#' @export
author_table <- function(keys, authors, aliases = NULL, sep = NULL) {
  parts <- split_authors(authors, sep = sep)
  lens <- lengths(parts)
  out <- data.table::data.table(
    doc = rep(as.character(keys), lens),
    author = as.character(unlist(parts, use.names = FALSE)),
    position = as.integer(unlist(lapply(lens, seq_len), use.names = FALSE))
  )
  if (!is.null(aliases)) {
    hit <- out$author %in% names(aliases)
    out$author[hit] <- unname(aliases[out$author[hit]])
  }
  unique(out, by = c("doc", "author"))
}
