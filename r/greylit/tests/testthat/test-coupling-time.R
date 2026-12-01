# Coupling fixture. Window 1 (2000-2001): front X cites x1..x6, front Y
# cites y1..y6. Window 2 (2002-2003): X continues (x1..x6), Y splits into
# Y1 (y1..y3 + y7, y8) and Y2 (y4..y6 + y9, y10), Z emerges (z1..z6).
# Every document also cites "u", a landmark reference everyone cites.
set.seed(11)
front <- function(prefix, years, n, refs, k = 4) {
  docs <- paste0(prefix, seq_len(n))
  rows <- lapply(docs, function(d) data.frame(source_key = d, target_key = c(sample(refs, k), "u")))
  list(edges = do.call(rbind, rows),
       docs = data.frame(key = docs, year = sample(years, n, TRUE),
                         authors = NA, title = docs))
}
cparts <- list(
  front("X1_", 2000:2001, 8, paste0("x", 1:6)),
  front("Y1_", 2000:2001, 8, paste0("y", 1:6)),
  front("X2_", 2002:2003, 8, paste0("x", 1:6)),
  front("YA_", 2002:2003, 8, c("y1", "y2", "y3", "y7", "y8")),
  front("YB_", 2002:2003, 8, c("y4", "y5", "y6", "y9", "y10")),
  front("Z2_", 2002:2003, 8, paste0("z", 1:6))
)
cedges <- do.call(rbind, lapply(cparts, `[[`, "edges"))
crefs <- unique(cedges$target_key)
cverts <- rbind(
  do.call(rbind, lapply(cparts, `[[`, "docs")),
  data.frame(key = crefs, year = 1995, authors = paste(toupper(crefs), "Q"), title = crefs)
)

test_that("coupling_over_time matches fronts by reference profile", {
  res <- coupling_over_time(cedges, cverts, window = 2)
  expect_s3_class(res, c("greylit_coupling_time", "greylit_network_time"))
  expect_equal(res$periods$n_clusters, c(2L, 4L))

  comm <- function(p, k) res$nodes[period == p & key == k, community]
  lin <- function(p, k) res$nodes[period == p & key == k, lineage]

  # X continues: same lineage even though no document recurs
  expect_equal(lin(1, "X1_1"), lin(2, "X2_1"))
  # Y splits into two, one inherits Y's lineage
  y_from <- comm(1, "Y1_1")
  tr_y <- res$transitions[from_period == 1 & from_community == y_from]
  expect_equal(nrow(tr_y), 2)
  expect_true(all(tr_y$kind == "split"))
  expect_equal(sum(c(lin(2, "YA_1"), lin(2, "YB_1")) == lin(1, "Y1_1")), 1)
  # Z emerges, and the universal reference "u" didn't tie it to anything
  expect_equal(res$clusters[period == 2 & community == comm(2, "Z2_1"), event], "emerge")
  expect_equal(nrow(res$transitions[to_community == comm(2, "Z2_1")]), 0)
  # flow ribbons fit inside their blocks
  out_w <- res$transitions[, list(s = sum(a_width)), by = list(from_period, from_community)]
  out_w[res$clusters, n := i.n_nodes, on = c(from_period = "period", from_community = "community")]
  expect_true(all(out_w$s <= out_w$n + 1e-9))
})

test_that("coupling clusters and lineages are named after their references", {
  res <- coupling_over_time(cedges, cverts, window = 2)
  x_lin <- res$nodes[key == "X1_1", lineage]
  expect_match(res$lineages[lineage == x_lin, name], "^X\\d")
  expect_true("top_references" %in% names(res$clusters))
  expect_true(all(c("item", "n", "w") %in% names(res$profiles)))
  # the universal reference carries no weight; front-specific ones do
  p1 <- res$profiles[period == 1 & community == res$nodes[period == 1 & key == "X1_1", community]]
  expect_equal(p1[item == "u", w], 0)
  expect_true(all(p1[item != "u", w] > 0))
})

test_that("coupling fixture: by raw counts, 'u' dominates every profile", {
  # sanity check that the weighting above is doing real work
  res <- coupling_over_time(cedges, cverts, window = 2)
  p1 <- res$profiles[period == 1]
  expect_true(all(p1[item == "u", n] > p1[item != "u", max(n), by = community]$V1))
})

test_that("random citing behavior does not produce lineages", {
  set.seed(5)
  nr <- 400
  pop <- 1 / (1:nr)^0.9
  docs <- sprintf("d%03d", 1:600)
  ed <- data.table::rbindlist(lapply(docs, function(d) data.table::data.table(
    source_key = d, target_key = unique(sprintf("r%03d", sample.int(nr, 20, TRUE, prob = pop))))))
  vv <- data.frame(key = c(docs, sprintf("r%03d", 1:nr)),
                   year = c(sample(2000:2009, 600, TRUE), rep(1990, nr)))
  expect_message(res <- coupling_over_time(ed, vv, window = 5), "weak cluster structure")
  expect_true(all(res$periods$modularity_excess < 0.1))
  expect_equal(nrow(res$transitions), 0)
  expect_true(all(is.na(res$clusters$lineage)))
  expect_output(print(res), "weak; not tracked")
  # opting out tracks them anyway
  res_all <- coupling_over_time(ed, vv, window = 5, min_modularity_excess = -Inf)
  expect_gt(nrow(res_all$lineages), 0)
})

test_that("planted fronts clearly beat the shuffled null", {
  res <- coupling_over_time(cedges, cverts, window = 2)
  expect_true(all(res$periods$modularity_excess > 0.1))
  expect_false(any(res$periods$weak_structure))
  expect_output(print(res), "null")
  # the null model doesn't disturb the caller's RNG stream
  set.seed(42); a <- runif(1)
  set.seed(42); invisible(coupling_over_time(cedges, cverts, window = 2)); b <- runif(1)
  expect_identical(a, b)
})

test_that("coupling_over_time supports node matching with sliding windows", {
  res <- coupling_over_time(cedges, cverts, window = 3, step = 1, match_on = "nodes")
  expect_equal(res$params$match_on, "nodes")
  expect_gt(nrow(res$transitions), 0)
})

test_that("coauthorship_over_time tracks collaboration clusters", {
  # Team T {t1..t4} active throughout; team S {s1..s4} only in window 2.
  docs <- data.frame(
    key = paste0("p", 1:8),
    year = c(2000, 2001, 2000, 2001, 2002, 2003, 2002, 2003),
    authors = c("T1, T2, T3", "T2, T3, T4", "T1, T4, T2", "T3, T4, T1",
                "T1, T2, T3, T4", "T2, T4, T1", "S1, S2, S3", "S2, S3, S4"),
    kind = "corpus"
  )
  res <- coauthorship_over_time(docs, window = 2)
  expect_s3_class(res, c("greylit_coauthorship_time", "greylit_network_time"))
  lt <- unique(res$nodes[key == "T1", lineage])
  expect_length(lt, 1)
  s_ev <- res$clusters[period == 2 & community == res$nodes[period == 2 & key == "S1", community], event]
  expect_equal(s_ev, "emerge")
  expect_true("total_docs" %in% names(res$clusters))
  expect_output(print(res), "co-authorship over time")
  expect_error(coauthorship_over_time(docs[, c("key", "year")]), "authors")
})

test_that("plot and period_graph work for coupling and co-authorship", {
  skip_if_not_installed("ggplot2")
  skip_if_not_installed("ggrepel")
  res <- coupling_over_time(cedges, cverts, window = 2)
  before <- data.table::copy(res$nodes)
  for (type in c("flow", "panels")) {
    p <- plot(res, type = type)
    expect_s3_class(p, "ggplot")
    f <- tempfile(fileext = ".png")
    suppressWarnings(ggplot2::ggsave(f, p, width = 6, height = 4, dpi = 72))
    expect_gt(file.size(f), 0)
    unlink(f)
  }
  expect_identical(res$nodes, before) # plotting must not modify the object
  g <- period_graph(res, 2)
  expect_true(all(c("color", "size", "label") %in% igraph::vertex_attr_names(g)))
  expect_output(print(res), "reference-profile cosine")
})
