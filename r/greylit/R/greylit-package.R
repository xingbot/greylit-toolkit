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
  "source_key", "target_key", "key", "title", "n", "n_citing_docs",
  "a", "b", "i.a", "x.b", "g", "i", "id", "gsize", "weight", "strength",
  "doc", "author", "kind", "position", "norm", "i.display", "n_works",
  "n_citations", "community", "item",
  "x", "y", "size", "label", "width", "color", ".group", ".value"
))
