#' greylit: citation, cocitation, coupling, and co-authorship networks from a purpose-built corpus
#'
#' @keywords internal
#' @import data.table
#' @importFrom utils head
"_PACKAGE"

## usethis namespace: start
## usethis namespace: end
NULL

# Column names used inside data.table `[` and ggplot2::aes() calls.
utils::globalVariables(c(
  "ambiguous", "s", "published_id", "preprint_id", "doc_id", "person_id",
  "source_key", "target_key", "key", "title", "n", "n_citing_docs",
  "a", "b", "i.a", "x.b", "g", "i", "id", "gsize", "weight", "strength",
  "doc", "author", "kind", "position", "norm", "i.display", "n_works",
  "n_citations", "community", "item",
  "cite_year", "period", "tracked", "lineage", "i.lineage", "from_period",
  "to_period", "from_community", "to_community", "a_comm", "b_comm", "na",
  "nb", "i.na", "i.nb", "jaccard", "n_shared", "out_deg", "in_deg",
  "from_lin", "has_pred", "has_succ", "i.k", "event", "ymin", "ymax",
  "fillc", "a_min", "b_min", "a_lin", "b_lin", "i.ymin", "a0", "b0", "id",
  "from", "to", "plabel", "panel", "x0", "y0", "alpha", "peak_nodes",
  "n_periods", "cites", "from_lineage", "to_lineage", "n_nodes", "start",
  "end", "total_citations",
  ".size", ".rank", ".sz", "total", "top_references", "i.top_references",
  "similarity", "a_width", "b_width", "size_a", "size_b", "i.n_nodes", "dot",
  "wa", "wb", "w", "i.norm", "score", "i.df", "authors", "n_c", "i.n_c", "df", "modularity", "weak_structure", "modularity_null", "modularity_excess", "i.n_big", "n_big",
  "x", "y", "size", "label", "width", "color", ".group", ".value"
))
