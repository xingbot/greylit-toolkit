make_tables_dir <- function() {
  dir <- file.path(tempdir(), paste0("greylit-test-", as.integer(runif(1, 1, 1e9))))
  dir.create(dir)
  vertices <- data.frame(key = c("a", "b"), title = c("A", "B"), kind = c("corpus", "external"))
  edges <- data.frame(source_key = "a", target_key = "b", confidence = "high")
  write.csv(vertices, file.path(dir, "documents.csv"), row.names = FALSE)
  write.csv(edges, file.path(dir, "citation_edges.csv"), row.names = FALSE)
  dir
}

test_that("read_greylit_tables reads CSV when format = 'csv'", {
  dir <- make_tables_dir()
  on.exit(unlink(dir, recursive = TRUE))
  tabs <- read_greylit_tables(dir, format = "csv")
  expect_equal(nrow(tabs$vertices), 2)
  expect_equal(nrow(tabs$edges), 1)
  expect_true(data.table::is.data.table(tabs$vertices))
})

test_that("read_greylit_tables 'auto' falls back to CSV when no Parquet file exists", {
  dir <- make_tables_dir()
  on.exit(unlink(dir, recursive = TRUE))
  tabs <- read_greylit_tables(dir, format = "auto")
  expect_equal(nrow(tabs$vertices), 2)
})

test_that("read_greylit_tables errors clearly when the CSV is missing", {
  dir <- file.path(tempdir(), paste0("greylit-test-empty-", as.integer(runif(1, 1, 1e9))))
  dir.create(dir)
  on.exit(unlink(dir, recursive = TRUE))
  expect_error(read_greylit_tables(dir, format = "csv"), "not found")
})

test_that("read_greylit_tables errors clearly when format='parquet' but arrow is unavailable", {
  skip_if(requireNamespace("arrow", quietly = TRUE), "arrow is installed; can't test the missing-package path")
  dir <- make_tables_dir()
  on.exit(unlink(dir, recursive = TRUE))
  # No parquet file written here, but the missing-arrow check should fire
  # before the missing-file check for format = "parquet" with no arrow.
  file.create(file.path(dir, "documents.parquet"))
  expect_error(read_greylit_tables(dir, format = "parquet"), "arrow")
})
