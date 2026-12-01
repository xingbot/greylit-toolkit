# Window 1 (2000-2001): fronts A {a1..a4} and B {b1..b4}.
# Window 2 (2002-2003): A continues; B splits into {b1,b2,b5} and
# {b3,b4,b6}; C {c1..c4} emerges. Each citing document cites a whole group,
# so every front is a clique and community detection is unambiguous.
mk <- function(prefix, year, n, targets) {
  docs <- paste0(prefix, seq_len(n))
  list(
    edges = data.frame(source_key = rep(docs, each = length(targets)),
                       target_key = rep(targets, n)),
    docs = data.frame(key = docs, year = year)
  )
}
parts <- list(
  mk("wa", 2000, 3, paste0("a", 1:4)), mk("wb", 2001, 3, paste0("b", 1:4)),
  mk("xa", 2002, 3, paste0("a", 1:4)), mk("xb", 2003, 3, c("b1", "b2", "b5")),
  mk("xd", 2003, 3, c("b3", "b4", "b6")), mk("xc", 2002, 3, paste0("c", 1:4))
)
tedges <- do.call(rbind, lapply(parts, `[[`, "edges"))
works <- c(paste0("a", 1:4), paste0("b", 1:6), paste0("c", 1:4))
tverts <- rbind(
  do.call(rbind, lapply(parts, function(p) cbind(p$docs, authors = NA, title = p$docs$key))),
  data.frame(key = works, year = 1990, authors = paste(toupper(works), "X"), title = works)
)

run <- function(...) cocitation_over_time(tedges, tverts, window = 2, min_citations = 1, ...)

test_that(".make_periods handles window/step, sliding, breaks, cumulative", {
  p <- greylit:::.make_periods(c(2000L, 2009L), 5, 5, NULL, FALSE)
  expect_equal(p$start, c(2000L, 2005L))
  expect_equal(p$end, c(2004L, 2009L))
  expect_equal(p$label[1], "2000–2004")

  s <- greylit:::.make_periods(c(2000L, 2006L), 4, 2, NULL, FALSE)
  expect_equal(s$start, c(2000L, 2002L, 2004L))
  expect_equal(s$end, c(2003L, 2005L, 2006L))

  b <- greylit:::.make_periods(c(1990L, 2030L), 5, 5, c(2000, 2010, 2020), FALSE)
  expect_equal(b$end, c(2009L, 2019L))

  cu <- greylit:::.make_periods(c(2000L, 2009L), 5, 5, NULL, TRUE)
  expect_equal(cu$start, c(2000L, 2000L))
})

test_that("cocitation_over_time finds continue, split, and emerge", {
  res <- run()
  expect_s3_class(res, "greylit_cocitation_time")
  expect_equal(nrow(res$periods), 2)
  expect_equal(res$periods$n_clusters, c(2L, 4L))

  comm_of <- function(p, k) res$nodes[period == p & key == k, community]
  lin_of <- function(p, k) res$nodes[period == p & key == k, lineage]

  # A continues under the same lineage
  expect_equal(lin_of(1, "a1"), lin_of(2, "a1"))
  # B splits: b1/b2 and b3/b4 in different clusters in window 2
  expect_false(comm_of(2, "b1") == comm_of(2, "b3"))
  tr_b <- res$transitions[from_community == comm_of(1, "b1")]
  expect_equal(nrow(tr_b), 2)
  expect_true(all(tr_b$kind == "split"))
  expect_equal(tr_b$similarity, c(0.5, 0.5))
  # one child continues B's lineage, the other starts a new one
  expect_equal(sum(c(lin_of(2, "b1"), lin_of(2, "b3")) == lin_of(1, "b1")), 1)
  # C emerges
  ev_c <- res$clusters[period == 2 & community == comm_of(2, "c1"), event]
  expect_equal(ev_c, "emerge")
  expect_equal(nrow(res$lineages), 4)
  expect_output(print(res), "1 emerge, 2 split, 0 merge, 0 dissolve")
})

test_that("labels are stable across windows", {
  res <- run()
  expect_equal(unique(res$nodes[key == "a1", label]), "A1 1990")
})

test_that("citing documents without a year are reported and dropped", {
  v <- tverts
  v$year[v$key == "wa1"] <- NA
  expect_message(run_v <- cocitation_over_time(tedges, v, window = 2, min_citations = 1),
                 "1 of 18 citing docs")
  expect_equal(run_v$params$units_without_year, 1L)
})

test_that("cocitation_over_time validates inputs", {
  expect_error(cocitation_over_time(tedges, tverts[, c("key", "title")]), "year")
  expect_error(cocitation_over_time(tedges, tverts, year_range = c(1800, 1801)), "with a year in range")
})

test_that("author level runs over time", {
  res <- run(level = "authors")
  expect_equal(res$params$level, "authors")
  expect_true(all(c("A1 X", "B5 X") %in% res$nodes$key))
  expect_equal(res$periods$n_clusters, c(2L, 4L))
})

test_that("period_graph returns a styled graph colored by lineage", {
  res <- run()
  g <- period_graph(res, 2)
  expect_true(igraph::is_igraph(g))
  expect_equal(igraph::vcount(g), 14 - 0) # all window-2 works (a, b1-6, c)
  cols <- stats::setNames(igraph::V(g)$color, igraph::V(g)$name)
  expect_equal(cols[["a1"]], cols[["a4"]])
  expect_false(cols[["a1"]] == cols[["c1"]])
  expect_identical(igraph::vcount(period_graph(res, "2002–2003")), igraph::vcount(g))
  expect_error(period_graph(res, 9), "Unknown period")
})

test_that("plot.greylit_cocitation_time draws flow and panels", {
  skip_if_not_installed("ggplot2")
  skip_if_not_installed("ggrepel")
  res <- run()
  for (type in c("flow", "panels")) {
    p <- plot(res, type = type)
    expect_s3_class(p, "ggplot")
    f <- tempfile(fileext = ".png")
    suppressWarnings(ggplot2::ggsave(f, p, width = 6, height = 4, dpi = 72))
    expect_gt(file.size(f), 0)
    unlink(f)
  }
})
