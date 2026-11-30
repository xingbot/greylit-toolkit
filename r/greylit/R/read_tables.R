#' Read a greylit-toolkit vertex/edge table pair
#'
#' Reads the `documents` (vertices) and `citation_edges` (edges) tables
#' written by the Python package's `greylit export-network` command
#' (`greylit.export.write_network_tables`). Prefers Parquet when present
#' (required at real scale) and falls back to the CSV copy that is also
#' written for small corpora, so this works even without the `arrow`
#' package installed as long as the CSV files are present.
#'
#' @param dir Directory containing `documents.parquet`/`.csv` and
#'   `citation_edges.parquet`/`.csv`.
#' @param format One of `"auto"` (default: Parquet if it exists, else CSV),
#'   `"parquet"`, or `"csv"`.
#'
#' @return A list with two `data.table`s: `vertices` and `edges`.
#' @export
read_greylit_tables <- function(dir, format = c("auto", "parquet", "csv")) {
  format <- match.arg(format)
  list(
    vertices = .read_one_table(file.path(dir, "documents"), format),
    edges = .read_one_table(file.path(dir, "citation_edges"), format)
  )
}

.read_one_table <- function(stem, format) {
  parquet_path <- paste0(stem, ".parquet")
  csv_path <- paste0(stem, ".csv")

  use_parquet <- switch(format,
    parquet = TRUE,
    csv = FALSE,
    auto = file.exists(parquet_path)
  )

  if (use_parquet) {
    if (!file.exists(parquet_path)) {
      stop("Parquet file not found: ", parquet_path, call. = FALSE)
    }
    if (!requireNamespace("arrow", quietly = TRUE)) {
      stop(
        "Reading '", basename(parquet_path), "' requires the 'arrow' package. ",
        "Install it with install.packages(\"arrow\"), or re-run ",
        "read_greylit_tables(dir, format = \"csv\") if a CSV copy exists ",
        "(written automatically for corpora at or below the export's csv_threshold).",
        call. = FALSE
      )
    }
    data.table::as.data.table(arrow::read_parquet(parquet_path))
  } else {
    if (!file.exists(csv_path)) {
      stop(
        "CSV file not found: ", csv_path, ". CSV copies are only written for ",
        "corpora at or below the export's csv_threshold (large corpora: ",
        "install 'arrow' and use format = \"parquet\").",
        call. = FALSE
      )
    }
    data.table::fread(csv_path)
  }
}
