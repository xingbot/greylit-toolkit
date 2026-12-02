make_dir <- function() {
  d <- file.path(tempdir(), paste0("glcorpus-", as.integer(runif(1, 1, 1e9))))
  dir.create(d)
  works <- data.frame(key = c("pre", "pub", "c1", "c2", "x"), year = c(2022, 2023, 2023, 2024, 2024),
                      title = c("P", "P", "C1", "C2", "X"))
  edges <- data.frame(source_key = c("c1", "c1", "c2", "c2", "x", "pre"),
                      target_key = c("pre", "x", "pub", "x", "pre", "pub"), year = 2023)
  versions <- data.frame(preprint_id = "pre", published_id = "pub", ambiguous = FALSE)
  auth <- data.frame(doc_id = c("d1", "d1", "d1", "d2", "d2", "d3", "d3"),
                     person_id = c("A", "B", "C", "A", "B", "C", "D"), position = c(1, 2, 3, 1, 2, 1, 2),
                     year = c(2018, 2018, 2018, 2024, 2024, 2024, 2024))
  persons <- data.frame(person_id = c("A", "B", "C", "D"), display_name = c("Ada", "Bo", "Cy", "Di"),
                        in_roster = c(TRUE, FALSE, TRUE, FALSE))
  for (n in c("works", "citation_edges", "versions", "authorships", "persons")) {
    write.csv(switch(n, works = works, citation_edges = edges, versions = versions, authorships = auth,
                     persons = persons), file.path(d, paste0(n, ".csv")), row.names = FALSE)
  }
  d
}

test_that("read_greylit_corpus reads all tables", {
  d <- make_dir()
  on.exit(unlink(d, recursive = TRUE))
  x <- read_greylit_corpus(d, format = "csv")
  expect_setequal(names(x), c("works", "edges", "versions", "authorships", "persons"))
  file.remove(file.path(d, "persons.csv"), file.path(d, "authorships.csv"))
  expect_false("persons" %in% names(read_greylit_corpus(d, format = "csv")))
})

test_that("collapse_versions merges preprint and published version", {
  d <- make_dir()
  on.exit(unlink(d, recursive = TRUE))
  x <- read_greylit_corpus(d, format = "csv")
  e <- collapse_versions(x$edges, x$versions)
  expect_false(any(c(e$source_key, e$target_key) == "pre"))
  expect_equal(nrow(e[source_key == "c1" & target_key == "pub"]), 1)  # was c1 -> pre
  expect_equal(nrow(e[source_key == "c2" & target_key == "pub"]), 1)  # deduplicated
  expect_equal(nrow(e[source_key == target_key]), 0)                  # pre -> pub self-loop dropped
  expect_equal(attr(e, "collapsed"), 3L)
  expect_equal(nrow(collapse_versions(x$edges, NULL)), nrow(x$edges))
})

test_that("build_coauthor_graph_ids uses person IDs, windows and attributes", {
  d <- make_dir()
  on.exit(unlink(d, recursive = TRUE))
  x <- read_greylit_corpus(d, format = "csv")
  g <- build_coauthor_graph_ids(x$authorships, x$persons)
  expect_setequal(igraph::V(g)$name, c("A", "B", "C", "D"))
  el <- igraph::as_data_frame(g, "edges")
  expect_equal(el$weight[(el$from == "A" & el$to == "B") | (el$from == "B" & el$to == "A")], 2)
  expect_equal(igraph::V(g)$display_name[igraph::V(g)$name == "A"], "Ada")
  g24 <- build_coauthor_graph_ids(x$authorships, years = c(2024, 2025))
  expect_equal(igraph::ecount(g24), 2)  # A-B and C-D only
})

test_that("incremental pair_state equals a full rebuild", {
  set.seed(3)
  grp <- sample(sprintf("d%02d", 1:30), 300, TRUE)
  itm <- sample(sprintf("p%02d", 1:40), 300, TRUE)
  full <- pair_state_graph(pair_state(grp, itm), normalize = "salton")
  first <- grp %in% sprintf("d%02d", 1:15)
  st <- pair_state(grp[first], itm[first])
  st <- pair_state_add(st, grp[!first], itm[!first])
  inc <- pair_state_graph(st, normalize = "salton")
  key <- function(g) {
    e <- igraph::as_data_frame(g, "edges")
    e <- e[order(pmin(e$from, e$to), pmax(e$from, e$to)), ]
    data.frame(a = pmin(e$from, e$to), b = pmax(e$from, e$to), w = e$weight, s = round(e$strength, 10))
  }
  expect_equal(key(inc), key(full), ignore_attr = TRUE)
  # same groups again: skipped with a warning, counts unchanged
  expect_warning(st2 <- pair_state_add(st, grp[!first], itm[!first]), "already counted")
  expect_equal(nrow(st2$pairs), nrow(st$pairs))
  expect_error(pair_state_add(st, grp[!first], itm[!first], on_duplicate = "error"), "already counted")
  expect_output(print(st), "pair_state")
})

test_that("pair_state skips oversized groups consistently", {
  st <- pair_state(c("big", "big", "big", "s", "s"), c("a", "b", "c", "a", "b"), max_group_size = 2)
  expect_equal(st$skipped, "big")
  expect_equal(nrow(st$pairs), 1)
  expect_warning(pair_state_add(st, c("big", "big"), c("x", "y")), "already counted")
})

test_that("structural_position contrasts the group per window", {
  # Roster member R bridges two otherwise separate teams in the later window.
  auth <- data.frame(
    doc_id = c("e1", "e1", "e2", "e2", "l1", "l1", "l1", "l2", "l2", "l2", "l3", "l3"),
    person_id = c("A", "B", "C", "D", "A", "B", "R", "C", "D", "R", "A", "B"),
    year = c(rep(2018, 4), rep(2024, 8)))
  persons <- data.frame(person_id = c("A", "B", "C", "D", "R"), in_roster = c(FALSE, FALSE, FALSE, FALSE, TRUE))
  windows <- data.frame(window = c("pre", "post"), start = c(2016, 2023), end = c(2022, 2025))
  res <- structural_position(auth, persons, windows, n_perm = 200)
  s <- res$summary
  expect_setequal(unique(s$window), c("pre", "post"))
  expect_equal(s[window == "pre" & metric == "betweenness", n_in_group], 0)  # R absent before
  post <- s[window == "post" & metric == "betweenness"]
  expect_equal(post$n_in_group, 1)
  expect_equal(post$mean_pct_in_group, 1)  # the bridge has the top betweenness
  expect_true(post$difference > 0 && !is.na(post$p_value))
  expect_true(all(c("value", "percentile", "in_group") %in% names(res$person)))
  # RNG of the caller untouched
  set.seed(42); a <- runif(1)
  set.seed(42); invisible(structural_position(auth, persons, windows, n_perm = 10)); b <- runif(1)
  expect_identical(a, b)
})
