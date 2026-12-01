# Two citing communities: d1-d3 cite works by Smith/Lee, d4-d6 cite works
# by Garcia/Patel; d7 bridges.
edges <- data.frame(
  source_key = c(rep(c("d1", "d2", "d3"), each = 3), rep(c("d4", "d5", "d6"), each = 3), "d7", "d7"),
  target_key = c(rep(c("w1", "w2", "w3"), 3), rep(c("w4", "w5", "w6"), 3), "w1", "w4"),
  stringsAsFactors = FALSE
)
vertices <- data.frame(
  key = c(paste0("d", 1:7), paste0("w", 1:7)),
  title = c(paste("Doc", 1:7), paste("Work", 1:7)),
  year = c(rep(2024, 7), 2010, 2012, 2015, 2011, 2013, 2016, 2020),
  authors = c(rep(NA, 7), "Smith J, Kim A", "Lee A.", "SMITH J", "Garcia M", "Patel R; Garcia M", "Patel R", "Orphan Z"),
  kind = c(rep("corpus", 7), rep("external", 7)),
  stringsAsFactors = FALSE
)

edge_w <- function(g, u, v) {
  el <- igraph::as_data_frame(g, what = "edges")
  el$weight[(el$from == u & el$to == v) | (el$from == v & el$to == u)]
}

test_that("build_author_cocitation_graph counts documents citing both authors (first author)", {
  expect_message(g <- build_author_cocitation_graph(edges, vertices), NA) # w7 isn't cited
  # Smith (w1, w3 merged "SMITH J"), Lee (w2), Garcia (w4), Patel (w5, w6)
  expect_setequal(igraph::V(g)$name, c("Smith J", "Lee A", "Garcia M", "Patel R"))
  expect_equal(edge_w(g, "Smith J", "Lee A"), 3)
  expect_equal(edge_w(g, "Garcia M", "Patel R"), 3)
  expect_equal(edge_w(g, "Smith J", "Garcia M"), 1) # d7
  v <- igraph::as_data_frame(g, what = "vertices")
  expect_equal(v$n_citations[v$name == "Smith J"], 4) # d1-d3 + d7
  expect_equal(v$n_works[v$name == "Smith J"], 2)
})

test_that("author_scope = 'all' adds co-authors of cited works", {
  g <- build_author_cocitation_graph(edges, vertices, author_scope = "all")
  expect_true("Kim A" %in% igraph::V(g)$name)
  # w5 lists Garcia too, so Garcia/Patel are co-cited through w5 alone as well
  expect_equal(edge_w(g, "Garcia M", "Patel R"), 3)
})

test_that("merge_variants = FALSE keeps spelling variants apart", {
  g <- build_author_cocitation_graph(edges, vertices, merge_variants = FALSE)
  expect_true(all(c("Smith J", "SMITH J") %in% igraph::V(g)$name))
})

test_that("author cocitation reports cited works with no author text", {
  v <- vertices
  v$authors[v$key == "w4"] <- NA
  expect_message(build_author_cocitation_graph(edges, v), "1 of 6 cited works")
})

test_that("author cocitation requires an authors column", {
  expect_error(build_author_cocitation_graph(edges, vertices[, c("key", "title")]), "authors")
  expect_error(cocitation_analysis(edges, level = "authors"), "authors")
})

test_that("cocitation_analysis (documents) returns graph, nodes, edges, clusters", {
  res <- cocitation_analysis(edges, vertices, min_citations = 1)
  expect_s3_class(res, "greylit_cocitation")
  expect_true(igraph::is_igraph(res$graph))
  expect_equal(nrow(res$nodes), 6)
  expect_equal(res$nodes$key[1], "w1") # cited by 4 docs
  expect_true(all(c("label", "community", "pagerank", "title") %in% names(res$nodes)))
  expect_equal(res$nodes$label[res$nodes$key == "w2"], "Lee 2012")
  expect_equal(nrow(res$clusters), 2)
  expect_equal(sum(res$clusters$n_nodes), 6)
  # the two topical groups end up in different clusters
  comm <- stats::setNames(res$nodes$community, res$nodes$key)
  expect_equal(length(unique(comm[c("w1", "w2", "w3")])), 1)
  expect_false(comm[["w1"]] == comm[["w5"]])
  expect_true("strength" %in% names(res$edges))
  expect_output(print(res), "2 clusters")
})

test_that("cocitation_analysis (authors) works end to end", {
  res <- cocitation_analysis(edges, vertices, level = "authors", min_citations = 1)
  expect_equal(res$params$level, "authors")
  expect_setequal(res$nodes$key, c("Smith J", "Lee A", "Garcia M", "Patel R"))
  expect_true("n_works" %in% names(res$nodes))
  expect_equal(nrow(res$clusters), 2)
  expect_output(print(res), "authors \\(first author\\)")
})

test_that("cocitation_analysis raises min_citations to respect max_nodes", {
  expect_message(
    res <- cocitation_analysis(edges, vertices, min_citations = 1, max_nodes = 2),
    "using min_citations = 4"
  )
  expect_equal(res$params$min_citations, 4L)
  expect_equal(res$params$min_citations_requested, 1)
})

test_that(".auto_min_citations picks the smallest sufficient threshold", {
  counts <- c(10, 8, 5, 5, 3, 1, 1)
  expect_equal(greylit:::.auto_min_citations(counts, 1, Inf), 1L)
  expect_equal(greylit:::.auto_min_citations(counts, 1, 3), 6L)
  expect_equal(greylit:::.auto_min_citations(counts, 1, 4), 4L)
})

test_that("plot.greylit_cocitation names clusters in the legend", {
  skip_if_not_installed("ggraph")
  skip_if_not_installed("ggrepel")
  res <- cocitation_analysis(edges, vertices, min_citations = 1)
  p <- plot(res)
  expect_s3_class(p, "ggplot")
  f <- tempfile(fileext = ".png")
  on.exit(unlink(f))
  suppressWarnings(ggplot2::ggsave(f, p, width = 6, height = 4, dpi = 72))
  expect_gt(file.size(f), 0)
})

test_that("cocitation_analysis raises min_weight to respect max_edges", {
  expect_message(
    res <- cocitation_analysis(edges, vertices, min_citations = 1, max_edges = 6),
    "using min_weight = 2"
  )
  expect_equal(res$params$min_weight, 2L)
  expect_true(all(res$edges$weight >= 2))
  expect_equal(nrow(res$edges), 6)
  expect_output(print(res), "raised from 1")
})
