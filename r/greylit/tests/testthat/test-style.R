two_cliques <- function() {
  e <- rbind(
    t(utils::combn(c("a1", "a2", "a3", "a4"), 2)),
    t(utils::combn(c("b1", "b2", "b3", "b4"), 2)),
    c("a1", "b1")
  )
  g <- igraph::graph_from_edgelist(e, directed = FALSE)
  igraph::E(g)$weight <- c(rep(3, 12), 1)
  igraph::V(g)$authors <- c("Smith J", "Smith J", "Lee A", NA, "Garcia M", "Patel R", "Patel R", "Chen W")
  igraph::V(g)$year <- c(2020, 2020, 2021, 2022, 2019, 2023, 2023, NA)
  igraph::V(g)$title <- paste("A long title for document number", 1:8, "about policy")
  igraph::V(g)$kind <- c(rep("corpus", 5), rep("external", 3))
  g
}

test_that("add_metrics adds requested attributes and size-ranked communities", {
  g <- add_metrics(two_cliques())
  va <- igraph::vertex_attr_names(g)
  expect_true(all(c("degree", "strength", "pagerank", "community") %in% va))
  expect_false("in_degree" %in% va) # undirected
  comm <- igraph::V(g)$community
  expect_equal(length(unique(comm)), 2)
  expect_equal(length(unique(comm[1:4])), 1)
  expect_true(all(comm %in% 1:2))
})

test_that("add_metrics handles directed graphs (in_degree, community)", {
  g <- build_citation_graph(data.frame(source_key = c("s1", "s1", "s2"), target_key = c("a", "b", "a")))
  g <- add_metrics(g, metrics = c("in_degree", "community", "betweenness"))
  expect_equal(igraph::V(g)$in_degree[igraph::V(g)$name == "a"], 2)
  expect_length(igraph::V(g)$community, igraph::vcount(g))
})

test_that("detect_communities is reproducible with a seed", {
  g <- two_cliques()
  expect_identical(detect_communities(g, seed = 7), detect_communities(g, seed = 7))
})

test_that("prune_graph applies top_n, min_weight, giant_component", {
  g <- two_cliques()
  expect_equal(igraph::vcount(prune_graph(g, top_n = 3)), 3)
  cut <- prune_graph(g, min_weight = 2)
  expect_equal(igraph::ecount(cut), 12)
  expect_equal(igraph::vcount(prune_graph(cut, giant_component = TRUE)), 4)
  expect_error(prune_graph(g, top_n = 2, by = "nope"), "Unknown metric")
})

test_that("short_labels builds Surname Year with disambiguation and title fallback", {
  skip_if_not(l10n_info()[["UTF-8"]], "ellipsis checks need a UTF-8 locale")
  lab <- short_labels(
    c("Smith J, Lee A", "Smith J", "Lee A", NA),
    c(2020, 2020, NA, 2021),
    c("T1", "T2", "T3", "A rather long grey literature report title that goes on")
  )
  expect_equal(lab[1:3], c("Smith 2020a", "Smith 2020b", "Lee"))
  expect_match(lab[4], "^A rather long.*\u2026 \\(2021\\)$")
})

test_that("truncate_label truncates at word boundaries and wraps", {
  skip_if_not(l10n_info()[["UTF-8"]], "ellipsis checks need a UTF-8 locale")
  expect_equal(truncate_label("short", 10), "short")
  expect_equal(truncate_label("one two three four", 10), "one two\u2026")
  expect_equal(truncate_label("one two three", 100, wrap = 7), "one two\nthree")
})

test_that("style_graph sets color, size, labels, and legend", {
  g <- style_graph(two_cliques(), color_by = "community", size_by = "degree", label_top_n = 2)
  expect_true(all(c("color", "size", "label", "frame.color") %in% igraph::vertex_attr_names(g)))
  expect_equal(sum(!is.na(igraph::V(g)$label)), 2)
  expect_equal(length(unique(igraph::V(g)$color)), 2)
  leg <- igraph::graph_attr(g, "greylit_legend")
  expect_equal(leg$type, "categorical")
  expect_equal(names(leg$legend), c("1", "2"))
  expect_true(all(c("color", "width") %in% igraph::edge_attr_names(g)))
  # a1 and b1 bridge the cliques -> highest degree -> labeled
  labeled <- igraph::V(g)$name[!is.na(igraph::V(g)$label)]
  expect_setequal(labeled, c("a1", "b1"))
})

test_that("style_graph lumps categories beyond max_colors into Other", {
  g <- two_cliques()
  igraph::V(g)$grp <- letters[1:8]
  s <- style_graph(g, color_by = "grp", max_colors = 3)
  expect_equal(length(unique(igraph::V(s)$color)), 4)
  expect_true("Other" %in% names(igraph::graph_attr(s, "greylit_legend")$legend))
})

test_that("style_graph honors named palettes and continuous attributes", {
  g <- two_cliques()
  s <- style_graph(g, color_by = "kind", palette = c(corpus = "#FF0000", external = "#0000FF"))
  expect_equal(unique(igraph::V(s)$color[igraph::V(s)$kind == "corpus"]), "#FF0000")

  s2 <- style_graph(g, color_by = "year")
  leg <- igraph::graph_attr(s2, "greylit_legend")
  expect_equal(leg$type, "continuous")
  expect_equal(leg$range, c(2019, 2023))
  expect_equal(igraph::V(s2)$color[8], "#E0E0E0") # NA year -> na_color
})

test_that("style_graph errors helpfully on unknown attributes", {
  expect_error(style_graph(two_cliques(), color_by = "nope"), "Available")
})

test_that("plot_network renders with both engines", {
  g <- style_graph(two_cliques(), label_top_n = 4)
  f <- tempfile(fileext = ".png")
  on.exit(unlink(f))
  grDevices::png(f)
  expect_invisible(plot_network(g, engine = "igraph", title = "t"))
  grDevices::dev.off()
  expect_gt(file.size(f), 0)

  skip_if_not_installed("ggraph")
  skip_if_not_installed("ggrepel")
  p <- plot_network(g, engine = "ggraph", legend_labels = c("1" = "Cluster one"))
  expect_s3_class(p, "ggplot")
  f2 <- tempfile(fileext = ".png")
  on.exit(unlink(f2), add = TRUE)
  ggplot2::ggsave(f2, p, width = 5, height = 4, dpi = 72)
  expect_gt(file.size(f2), 0)

  p2 <- plot_network(style_graph(two_cliques(), color_by = "year"), engine = "ggraph")
  expect_s3_class(p2, "ggplot")
})

test_that("write_gephi_graphml writes r/g/b, size, label, x/y", {
  g <- style_graph(two_cliques(), label_top_n = 1)
  f <- tempfile(fileext = ".graphml")
  on.exit(unlink(f))
  write_gephi_graphml(g, f, layout = "fr")
  back <- igraph::read_graph(f, format = "graphml")
  va <- igraph::vertex_attr_names(back)
  expect_true(all(c("r", "g", "b", "size", "label", "x", "y") %in% va))
  expect_false(any(igraph::V(back)$label == "")) # all_labels = TRUE fills the rest
})
