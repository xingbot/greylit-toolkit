edges <- data.frame(
  source_key = c("s1", "s1", "s1", "s2", "s2", "s3"),
  target_key = c("a", "b", "c", "a", "c", "c"),
  stringsAsFactors = FALSE
)
vertices <- data.frame(
  key = c("s1", "s2", "s3", "a", "b", "c"),
  title = c("S1", "S2", "S3", "A", "B", "C"),
  year = c(2023, 2024, 2024, 2019, 2020, 2021),
  authors = c("Smith J, Lee A", "Lee A, Nguyen T", "Patel R", "Garcia M", NA, "Garcia M; Patel R"),
  kind = c("corpus", "corpus", "corpus", "external", "external", "external"),
  stringsAsFactors = FALSE
)

edge_weight <- function(g, u, v, attr = "weight") {
  el <- igraph::as_data_frame(g, what = "edges")
  el[[attr]][(el$from == u & el$to == v) | (el$from == v & el$to == u)]
}

test_that(".pair_counts matches a brute-force count on random data", {
  set.seed(42)
  grp <- sample(sprintf("d%02d", 1:40), 400, replace = TRUE)
  itm <- sample(sprintf("r%03d", 1:60), 400, replace = TRUE)
  got <- greylit:::.pair_counts(grp, itm)

  sets <- split(itm, grp)
  sets <- lapply(sets, unique)
  brute <- list()
  for (s in sets) {
    if (length(s) < 2) next
    cmb <- utils::combn(sort(s), 2)
    k <- paste(cmb[1, ], cmb[2, ])
    for (kk in k) brute[[kk]] <- (brute[[kk]] %||% 0) + 1
  }
  got_k <- paste(pmin(got$a, got$b), pmax(got$a, got$b))
  expect_setequal(got_k, names(brute))
  expect_equal(got$weight[match(names(brute), got_k)], unname(unlist(brute)))
})

test_that("cocitation min_citations filters before pairing", {
  g <- build_cocitation_graph(edges, min_citations = 2)
  expect_setequal(igraph::V(g)$name, c("a", "c")) # b is cited once
  expect_equal(igraph::V(g)$n_citations[igraph::V(g)$name == "c"], 3)
})

test_that("cocitation normalize adds a strength attribute", {
  g <- build_cocitation_graph(edges, normalize = "salton")
  # a cited by 2, c by 3, co-cited 2 times -> 2 / sqrt(6)
  expect_equal(edge_weight(g, "a", "c", "strength"), 2 / sqrt(6))
  gj <- build_cocitation_graph(edges, normalize = "jaccard")
  expect_equal(edge_weight(gj, "a", "c", "strength"), 2 / (2 + 3 - 2))
})

test_that("cocitation max_refs_per_doc drops oversized documents", {
  g <- build_cocitation_graph(edges, max_refs_per_doc = 2)
  # only s2 (a, c) survives
  expect_equal(igraph::ecount(g), 1)
  expect_equal(edge_weight(g, "a", "c"), 1)
})

test_that("cocitation keep_isolates keeps uncocited works", {
  e <- rbind(edges, data.frame(source_key = "s4", target_key = "z"))
  expect_false("z" %in% igraph::V(build_cocitation_graph(e))$name)
  expect_true("z" %in% igraph::V(build_cocitation_graph(e, keep_isolates = TRUE))$name)
})

test_that("build_coupling_graph links documents sharing references", {
  g <- build_coupling_graph(edges, vertices)
  expect_setequal(igraph::V(g)$name, c("s1", "s2", "s3"))
  expect_equal(edge_weight(g, "s1", "s2"), 2) # share a, c
  expect_equal(edge_weight(g, "s1", "s3"), 1) # share c
  expect_equal(igraph::V(g)$n_references[igraph::V(g)$name == "s1"], 3)
  expect_equal(igraph::V(g)$title[igraph::V(g)$name == "s2"], "S2")
})

test_that("build_coupling_graph max_citing_per_ref drops ubiquitous refs", {
  g <- build_coupling_graph(edges, max_citing_per_ref = 2)
  # c (cited by 3) is ignored, so only a couples s1-s2
  expect_equal(igraph::ecount(g), 1)
  expect_equal(edge_weight(g, "s1", "s2"), 1)
})

test_that("split_authors follows the Python package's rules", {
  out <- split_authors(c("Smith J, Lee A", "Lee A; Nguyen T", "Garcia M and Patel R",
                         "Doe J et al.", NA, "A & B"))
  expect_equal(out[[1]], c("Smith J", "Lee A"))
  expect_equal(out[[2]], c("Lee A", "Nguyen T"))
  expect_equal(out[[3]], c("Garcia M", "Patel R"))
  expect_equal(out[[4]], "Doe J")
  expect_equal(out[[5]], character(0))
  expect_equal(out[[6]], c("A", "B"))
  expect_equal(split_authors("Smith, John; Lee, Ann", sep = ";")[[1]], c("Smith, John", "Lee, Ann"))
})

test_that("author_table gives positions and applies aliases", {
  at <- author_table(c("d1", "d2"), c("Smith J, Lee A", "Smith James"),
                     aliases = c("Smith James" = "Smith J"))
  expect_equal(nrow(at), 3)
  expect_equal(at$position[at$doc == "d1"], c(1L, 2L))
  expect_equal(sum(at$author == "Smith J"), 2)
})

test_that("build_coauthor_graph counts shared documents among corpus authors", {
  g <- build_coauthor_graph(vertices)
  expect_setequal(igraph::V(g)$name, c("Smith J", "Lee A", "Nguyen T", "Patel R"))
  expect_equal(igraph::V(g)$n_docs[igraph::V(g)$name == "Lee A"], 2)
  expect_equal(igraph::ecount(g), 2)
  expect_true("Patel R" %in% igraph::V(g)$name) # sole author kept as isolate

  g_all <- build_coauthor_graph(vertices, kinds = NULL)
  expect_equal(edge_weight(g_all, "Garcia M", "Patel R"), 1)
  expect_false("Patel R" %in% igraph::V(build_coauthor_graph(vertices, keep_isolates = FALSE))$name)
})

test_that("build_coauthor_graph handles a table with no authors", {
  v <- data.frame(key = "x", authors = NA_character_, kind = "corpus")
  g <- build_coauthor_graph(v)
  expect_equal(igraph::vcount(g), 0)
})
