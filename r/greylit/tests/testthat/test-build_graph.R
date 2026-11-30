edges <- data.frame(
  source_key = c("s1", "s1", "s1", "s2", "s2"),
  target_key = c("a", "b", "c", "a", "c"),
  confidence = "high",
  stringsAsFactors = FALSE
)
vertices <- data.frame(
  key = c("s1", "s2", "a", "b", "c"),
  title = c("S1", "S2", "A", "B", "C"),
  kind = c("corpus", "corpus", "external", "external", "external"),
  stringsAsFactors = FALSE
)

test_that("build_citation_graph builds a directed graph with all vertices", {
  g <- build_citation_graph(edges, vertices)
  expect_true(igraph::is_igraph(g))
  expect_true(igraph::is_directed(g))
  expect_equal(igraph::vcount(g), 5)
  expect_equal(igraph::ecount(g), 5)
  expect_true(igraph::are_adjacent(g, "s1", "a"))
})

test_that("build_citation_graph works without a vertices table", {
  g <- build_citation_graph(edges)
  expect_equal(igraph::vcount(g), 5)
})

test_that("build_cocitation_graph weights pairs by shared citing documents", {
  g <- build_cocitation_graph(edges, vertices)
  expect_false(igraph::is_directed(g))
  expect_equal(igraph::vcount(g), 3) # a, b, c
  expect_equal(igraph::ecount(g), 3) # a-b, a-c, b-c

  el <- igraph::as_data_frame(g, what = "edges")
  ac_weight <- el$weight[(el$from == "a" & el$to == "c") | (el$from == "c" & el$to == "a")]
  expect_equal(ac_weight, 2) # a and c co-cited by both s1 and s2
  ab_weight <- el$weight[(el$from == "a" & el$to == "b") | (el$from == "b" & el$to == "a")]
  expect_equal(ab_weight, 1) # a and b co-cited only by s1
})

test_that("build_cocitation_graph respects min_weight", {
  g <- build_cocitation_graph(edges, vertices, min_weight = 2)
  expect_equal(igraph::ecount(g), 1) # only a-c survives
})

test_that("build_cocitation_graph attaches vertex attributes when given", {
  g <- build_cocitation_graph(edges, vertices)
  titles <- igraph::vertex_attr(g, "title")
  expect_setequal(titles, c("A", "B", "C"))
})

test_that("build_cocitation_graph handles no co-citations gracefully", {
  single_doc_edges <- data.frame(source_key = "s1", target_key = "a")
  g <- build_cocitation_graph(single_doc_edges)
  expect_equal(igraph::ecount(g), 0)
})

test_that("most_cited ranks by distinct citing-document count", {
  ranked <- most_cited(edges, vertices, top_n = 5)
  expect_equal(ranked$key[1:2], c("a", "c"))
  expect_equal(ranked$n_citing_docs[1:2], c(2, 2))
  expect_equal(ranked$title[ranked$key == "a"], "A")
})

test_that("most_cited works without a vertices table", {
  ranked <- most_cited(edges, top_n = 5)
  expect_false("title" %in% names(ranked))
  expect_equal(nrow(ranked), 3)
})
