#' Short, readable labels for works: "Surname Year"
#'
#' Builds bibliometric-style node labels ("Garcia 2023", "Garcia 2023b")
#' from author and year columns, falling back to a truncated title where
#' there is no author (common for grey literature and for external stubs
#' parsed from reference strings). Duplicate labels get `a`/`b`/`c` suffixes
#' in input order so every label on a plot points at exactly one node.
#'
#' @param authors Raw author strings (split with [split_authors()]; the first
#'   name's first word is used as the surname).
#' @param year Publication years (may be `NA`).
#' @param title Titles, used when `authors` is missing.
#' @param title_width Max characters of title to use in the fallback.
#' @param sep Passed to [split_authors()].
#'
#' @return A character vector the same length as `authors`.
#' @export
short_labels <- function(authors, year = NULL, title = NULL, title_width = 40,
                         sep = NULL) {
  n <- length(authors)
  first <- vapply(split_authors(authors, sep = sep), function(p) {
    if (length(p) == 0) NA_character_ else p[[1]]
  }, character(1))
  surname <- sub("^([^[:space:],]+).*$", "\\1", first)

  yr <- if (is.null(year)) rep(NA, n) else year
  lab <- ifelse(is.na(surname), NA_character_,
    ifelse(is.na(yr), surname, paste(surname, yr))
  )

  if (!is.null(title)) {
    ttl <- truncate_label(title, title_width)
    fallback <- ifelse(is.na(yr) | is.na(ttl), ttl, paste0(ttl, " (", yr, ")"))
    lab[is.na(lab)] <- fallback[is.na(lab)]
  }

  dup <- !is.na(lab) & (duplicated(lab) | duplicated(lab, fromLast = TRUE))
  if (any(dup)) {
    idx <- stats::ave(seq_along(lab), lab, FUN = seq_along)
    lab[dup] <- paste0(lab[dup], .suffix(idx[dup]))
  }
  lab
}

# a, b, ..., z, aa, ab, ...
.suffix <- function(i) {
  vapply(i, function(k) {
    s <- character(0)
    while (k > 0) {
      k <- k - 1
      s <- c(letters[k %% 26 + 1], s)
      k <- k %/% 26
    }
    paste(s, collapse = "")
  }, character(1))
}

#' Truncate and optionally wrap label text
#'
#' @param x Character vector.
#' @param width Max characters (an ellipsis is added when truncated).
#' @param wrap Wrap onto lines of at most this many characters (`NULL`, the
#'   default, leaves a single line).
#' @return A character vector.
#' @export
truncate_label <- function(x, width = 40, wrap = NULL) {
  x <- gsub("\\s+", " ", trimws(as.character(x)))
  long <- !is.na(x) & nchar(x) > width
  x[long] <- paste0(sub("\\s+\\S*$", "", substr(x[long], 1, width - 1)), "\u2026")
  if (!is.null(wrap)) {
    ok <- !is.na(x)
    x[ok] <- vapply(x[ok], function(s) paste(strwrap(s, wrap + 1), collapse = "\n"), character(1))
  }
  x
}

#' Map vertex attributes to color, size, and labels
#'
#' Writes the standard `igraph` plotting attributes (`color`, `size`,
#' `label`, `frame.color` on vertices; `color`, `width` on edges) onto `g`, so
#' the result plots sensibly with `plot(g)`, [plot_network()], or after
#' [write_gephi_graphml()] in Gephi — one styling step, three outputs.
#'
#' **Color.** A categorical attribute (community, `kind`, `source_title`,
#' ...) gets a colorblind-safe qualitative palette (Okabe–Ito for up to 8
#' groups, then HCL "Dark 3"); only the `max_colors` largest groups get their
#' own color and the rest share `other_color`, because past ~10 hues colors
#' stop being distinguishable and a legend stops being readable. A numeric
#' attribute (`year`, `pagerank`, ...) gets a sequential palette
#' (`viridis` by default).
#'
#' **Labels.** Only the `label_top_n` vertices ranked by `label_by_metric`
#' get a label; every other vertex gets `NA` (which igraph and ggraph both
#' skip), because labeling everything is the main reason dense bibliometric
#' plots are unreadable.
#'
#' @param g An `igraph` graph.
#' @param color_by Vertex attribute to color by (e.g. `"community"`,
#'   `"kind"`, `"year"`), or `NULL` for a single `default_color`.
#' @param palette A vector of colors (named by category to pin specific
#'   categories to specific colors), or the name of a palette from
#'   `grDevices::hcl.pals()`/`grDevices::palette.pals()`. `NULL` picks a
#'   default as described above.
#' @param max_colors Max distinct categories to color (rest -> `other_color`).
#' @param other_color,default_color,na_color Fallback colors.
#' @param size_by Vertex attribute or metric (`"degree"`, `"strength"`,
#'   `"pagerank"`, `"n_citations"`, ...) to scale vertex size by, or `NULL`
#'   for a constant size.
#' @param size_range Min/max vertex size.
#' @param size_trans `"sqrt"` (default; area-proportional), `"log"`, or
#'   `"identity"`.
#' @param label Vertex attribute holding label text, or `"short"` (default) to
#'   build "Surname Year" labels via [short_labels()] from `authors`/`year`/
#'   `title` (falls back to `name` for e.g. co-authorship graphs).
#' @param label_top_n How many vertices to label (`Inf` = all, `0` = none).
#' @param label_by_metric Ranking for which vertices get labels (defaults to
#'   `size_by`, or degree).
#' @param label_width,label_wrap Passed to [truncate_label()].
#' @param edge_color Edge color; with `edge_alpha` applied.
#' @param edge_alpha Edge transparency (0–1). Lower it as edge count grows.
#' @param edge_width_range Min/max edge width, scaled by `edge_weight_attr`.
#' @param edge_weight_attr Edge attribute that drives width (`NULL` for
#'   constant width).
#' @param edge_color_by `"none"` (default) or `"source"`: color each edge by
#'   the color of one endpoint (the higher-ranked one), which reads well when
#'   coloring by community.
#'
#' @return `g` with plotting attributes set, plus a graph attribute
#'   `greylit_legend` (used by [plot_network()] to draw a legend).
#' @export
style_graph <- function(g,
                        color_by = "community",
                        palette = NULL,
                        max_colors = 8,
                        other_color = "#BDBDBD",
                        default_color = "#3B6EA8",
                        na_color = "#E0E0E0",
                        size_by = "degree",
                        size_range = c(3, 14),
                        size_trans = c("sqrt", "log", "identity"),
                        label = "short",
                        label_top_n = 20,
                        label_by_metric = NULL,
                        label_width = 40,
                        label_wrap = NULL,
                        edge_color = "#9E9E9E",
                        edge_alpha = NULL,
                        edge_width_range = c(0.3, 3),
                        edge_weight_attr = "weight",
                        edge_color_by = c("none", "source")) {
  size_trans <- match.arg(size_trans)
  edge_color_by <- match.arg(edge_color_by)
  nv <- igraph::vcount(g)
  ne <- igraph::ecount(g)
  if (nv == 0) {
    return(g)
  }

  # -- color ------------------------------------------------------------------
  legend <- NULL
  if (is.null(color_by)) {
    igraph::V(g)$color <- default_color
  } else {
    if (color_by == "community" && !"community" %in% igraph::vertex_attr_names(g)) {
      g <- add_metrics(g, metrics = "community")
    }
    if (!color_by %in% igraph::vertex_attr_names(g)) {
      stop("No vertex attribute '", color_by, "'. Available: ",
        paste(igraph::vertex_attr_names(g), collapse = ", "),
        call. = FALSE
      )
    }
    vals <- igraph::vertex_attr(g, color_by)
    mapped <- if (is.numeric(vals) && !color_by %in% c("community")) {
      .color_continuous(vals, palette, na_color)
    } else {
      .color_categorical(vals, palette, max_colors, other_color, na_color)
    }
    igraph::V(g)$color <- mapped$colors
    legend <- c(list(attr = color_by), mapped["legend"], mapped["type"], mapped["range"])
  }
  igraph::V(g)$frame.color <- .shade(igraph::V(g)$color, 0.7)

  # -- size -------------------------------------------------------------------
  if (is.null(size_by)) {
    igraph::V(g)$size <- mean(size_range)
  } else {
    s <- .vertex_score(g, size_by)
    s[!is.finite(s)] <- NA
    s <- switch(size_trans,
      sqrt = sqrt(pmax(s, 0)),
      log = log1p(pmax(s, 0)),
      identity = s
    )
    igraph::V(g)$size <- .rescale(s, size_range, fill = size_range[1])
  }

  # -- labels -----------------------------------------------------------------
  text <- if (identical(label, "short")) {
    va <- igraph::vertex_attr_names(g)
    if ("authors" %in% va || "title" %in% va) {
      lab <- short_labels(
        if ("authors" %in% va) igraph::V(g)$authors else rep(NA, nv),
        if ("year" %in% va) igraph::V(g)$year else NULL,
        if ("title" %in% va) igraph::V(g)$title else NULL,
        title_width = label_width
      )
      ifelse(is.na(lab), igraph::V(g)$name, lab)
    } else {
      igraph::V(g)$name
    }
  } else {
    as.character(igraph::vertex_attr(g, label))
  }
  text <- truncate_label(text, label_width, label_wrap)

  rank_by <- label_by_metric %||% size_by %||% "degree"
  show <- if (is.infinite(label_top_n)) {
    rep(TRUE, nv)
  } else if (label_top_n <= 0) {
    rep(FALSE, nv)
  } else {
    score <- .vertex_score(g, rank_by)
    seq_len(nv) %in% order(score, decreasing = TRUE)[seq_len(min(label_top_n, nv))]
  }
  text[!show] <- NA
  igraph::V(g)$label <- text

  # -- edges ------------------------------------------------------------------
  if (ne > 0) {
    alpha <- edge_alpha %||% .auto_edge_alpha(ne)
    if (edge_color_by == "source") {
      ends <- igraph::ends(g, igraph::E(g), names = FALSE)
      sz <- igraph::V(g)$size
      pick <- ifelse(sz[ends[, 1]] >= sz[ends[, 2]], ends[, 1], ends[, 2])
      igraph::E(g)$color <- grDevices::adjustcolor(igraph::V(g)$color[pick], alpha.f = alpha)
    } else {
      igraph::E(g)$color <- grDevices::adjustcolor(edge_color, alpha.f = alpha)
    }
    if (!is.null(edge_weight_attr) && edge_weight_attr %in% igraph::edge_attr_names(g)) {
      igraph::E(g)$width <- .rescale(sqrt(igraph::edge_attr(g, edge_weight_attr)),
        edge_width_range,
        fill = edge_width_range[1]
      )
    } else {
      igraph::E(g)$width <- edge_width_range[1]
    }
  }

  g <- igraph::set_graph_attr(g, "greylit_legend", legend)
  g
}

`%||%` <- function(a, b) if (is.null(a)) b else a

.default_qualitative <- function(n) {
  okabe <- c(
    "#0072B2", "#E69F00", "#009E73", "#CC79A7",
    "#56B4E9", "#D55E00", "#F0E442", "#000000"
  )
  if (n <= length(okabe)) okabe[seq_len(n)] else grDevices::hcl.colors(n, "Dark 3")
}

.resolve_palette <- function(palette, n, continuous = FALSE) {
  if (is.null(palette)) {
    return(if (continuous) grDevices::hcl.colors(n, "viridis") else .default_qualitative(n))
  }
  if (length(palette) == 1 && !grepl("^#", palette) && !palette %in% grDevices::colors()) {
    if (palette %in% grDevices::palette.pals()) {
      cols <- grDevices::palette.colors(palette = palette)
      return(rep_len(unname(cols), n))
    }
    return(grDevices::hcl.colors(n, palette))
  }
  palette
}

.color_categorical <- function(vals, palette, max_colors, other_color, na_color) {
  key <- as.character(vals)
  freq <- sort(table(key, useNA = "no"), decreasing = TRUE)
  cats <- names(freq)

  if (!is.null(palette) && !is.null(names(palette))) {
    # Named palette: pin those categories; everything else -> other_color.
    shown <- intersect(names(palette), cats)
    pal <- palette[shown]
  } else {
    shown <- if (is.numeric(vals)) {
      # e.g. community ids: keep numeric order (1 = largest) for the legend
      as.character(sort(as.numeric(cats)))[seq_len(min(max_colors, length(cats)))]
    } else {
      cats[seq_len(min(max_colors, length(cats)))]
    }
    pal <- stats::setNames(rep_len(.resolve_palette(palette, length(shown)), length(shown)), shown)
  }

  colors <- unname(pal[key])
  colors[is.na(colors)] <- other_color
  colors[is.na(key)] <- na_color

  legend <- pal
  if (length(setdiff(cats, shown)) > 0) legend <- c(legend, Other = other_color)
  list(colors = colors, legend = legend, type = "categorical", range = NULL)
}

.color_continuous <- function(vals, palette, na_color, n = 100) {
  pal <- .resolve_palette(palette, n, continuous = TRUE)
  rng <- range(vals, na.rm = TRUE)
  if (!all(is.finite(rng))) {
    return(list(colors = rep(na_color, length(vals)), legend = NULL, type = "continuous", range = NULL))
  }
  pos <- if (diff(rng) == 0) rep(1L, length(vals)) else {
    1L + floor((vals - rng[1]) / diff(rng) * (length(pal) - 1))
  }
  colors <- pal[pos]
  colors[is.na(vals)] <- na_color
  list(colors = colors, legend = pal, type = "continuous", range = rng)
}

.rescale <- function(x, to, fill) {
  rng <- range(x, na.rm = TRUE)
  out <- if (!all(is.finite(rng)) || diff(rng) == 0) {
    rep(mean(to), length(x))
  } else {
    to[1] + (x - rng[1]) / diff(rng) * diff(to)
  }
  out[is.na(out)] <- fill
  out
}

.shade <- function(cols, f) {
  m <- grDevices::col2rgb(cols) * f
  grDevices::rgb(m[1, ], m[2, ], m[3, ], maxColorValue = 255)
}

# Fewer edges -> more opaque; ~10k edges -> faint enough to see structure.
.auto_edge_alpha <- function(ne) {
  max(0.05, min(0.6, 6 / sqrt(ne)))
}
