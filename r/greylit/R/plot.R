#' Compute a layout suited to the graph's size
#'
#' @param g An `igraph` graph.
#' @param method `"auto"` (Fruchterman–Reingold up to `large` vertices, DrL
#'   above, which is built for 10^4–10^6 vertices), `"fr"`, `"drl"`, `"kk"`
#'   (Kamada–Kawai; slow but tidy for < ~500 vertices), `"stress"` (needs the
#'   `graphlayouts` package; very good for medium graphs), or a function
#'   taking `g` and returning a two-column matrix.
#' @param weight_attr Edge attribute used as attraction (stronger ties pull
#'   closer). `NULL` for unweighted.
#' @param large Vertex count at which `"auto"` switches to DrL.
#' @param seed Random seed, so the same graph gets the same picture.
#' @return A two-column numeric matrix, one row per vertex.
#' @export
layout_network <- function(g, method = "auto", weight_attr = "weight",
                           large = 3000, seed = 1) {
  if (is.function(method)) {
    return(method(g))
  }
  w <- if (!is.null(weight_attr) && weight_attr %in% igraph::edge_attr_names(g)) {
    igraph::edge_attr(g, weight_attr)
  } else {
    NULL
  }
  if (method == "auto") method <- if (igraph::vcount(g) > large) "drl" else "fr"

  old <- if (exists(".Random.seed", envir = globalenv())) get(".Random.seed", envir = globalenv()) else NULL
  on.exit(if (is.null(old)) rm(".Random.seed", envir = globalenv()) else assign(".Random.seed", old, envir = globalenv()))
  set.seed(seed)

  switch(method,
    fr = igraph::layout_with_fr(g, weights = w),
    drl = igraph::layout_with_drl(g, weights = w),
    kk = igraph::layout_with_kk(g, weights = if (is.null(w)) NULL else 1 / w),
    stress = {
      if (!requireNamespace("graphlayouts", quietly = TRUE)) {
        stop("method = \"stress\" needs the 'graphlayouts' package.", call. = FALSE)
      }
      graphlayouts::layout_with_stress(g, weights = if (is.null(w)) NA else 1 / w)
    },
    stop("Unknown layout method: ", method, call. = FALSE)
  )
}

#' Plot a styled network
#'
#' Draws a graph styled by [style_graph()] (or styles it with defaults if it
#' hasn't been). With `engine = "ggraph"` (the default when `ggraph` and
#' `ggrepel` are installed) labels are placed with `ggrepel`, which moves them
#' off each other and off the nodes and draws leader lines, and gets a white
#' halo so they stay legible over edges — the fix for overlapping labels in
#' default igraph/bibliometrix plots. `engine = "igraph"` needs no extra
#' packages and uses base graphics.
#'
#' @param g An `igraph` graph.
#' @param layout A layout matrix, or a `method` for [layout_network()].
#' @param engine `"auto"`, `"ggraph"`, or `"igraph"`.
#' @param legend Draw a color legend (default `TRUE`).
#' @param legend_title Legend title (defaults to the `color_by` attribute).
#' @param legend_labels Optional named character vector to rename legend
#'   entries, e.g. `c("1" = "Biosecurity policy", "2" = "AI governance")`.
#' @param label_size Label text size (ggraph: mm; igraph: `cex` = size / 3.5).
#' @param label_max_overlaps Passed to ggrepel; labels that can't be placed
#'   without exceeding this many overlaps are dropped rather than drawn on
#'   top of each other.
#' @param title,subtitle Plot titles.
#' @param seed Seed for layout and label repulsion.
#' @param ... Passed to `plot.igraph()` when `engine = "igraph"`.
#'
#' @return For ggraph, a `ggplot` object (print or `ggplot2::ggsave()` it);
#'   for igraph, `g` invisibly (drawn as a side effect).
#' @export
plot_network <- function(g, layout = "auto", engine = c("auto", "ggraph", "igraph"),
                         legend = TRUE, legend_title = NULL, legend_labels = NULL,
                         label_size = 3, label_max_overlaps = 30,
                         title = NULL, subtitle = NULL, seed = 1, ...) {
  engine <- match.arg(engine)
  if (engine == "auto") {
    engine <- if (requireNamespace("ggraph", quietly = TRUE) &&
      requireNamespace("ggrepel", quietly = TRUE)) {
      "ggraph"
    } else {
      "igraph"
    }
  }
  if (!"color" %in% igraph::vertex_attr_names(g)) g <- style_graph(g)

  lay <- if (is.matrix(layout)) layout else layout_network(g, layout, seed = seed)
  leg <- igraph::graph_attr(g, "greylit_legend")
  if (!is.null(leg) && !is.null(legend_labels) && identical(leg$type, "categorical")) {
    hit <- names(leg$legend) %in% names(legend_labels)
    names(leg$legend)[hit] <- legend_labels[names(leg$legend)[hit]]
  }
  if (!is.null(leg)) leg$title <- legend_title %||% leg$attr

  if (engine == "ggraph") {
    .plot_ggraph(g, lay, leg, legend, label_size, label_max_overlaps, title, subtitle, seed)
  } else {
    .plot_igraph(g, lay, leg, legend, label_size, title, ...)
  }
}

.plot_ggraph <- function(g, lay, leg, legend, label_size, max_overlaps, title, subtitle, seed) {
  for (p in c("ggraph", "ggplot2", "ggrepel")) {
    if (!requireNamespace(p, quietly = TRUE)) {
      stop("engine = \"ggraph\" needs the '", p, "' package.", call. = FALSE)
    }
  }
  # ggraph wants a plain data.frame layout with x/y
  lay_df <- data.frame(x = lay[, 1], y = lay[, 2])
  gg <- ggraph::ggraph(g, layout = "manual", x = lay_df$x, y = lay_df$y)

  if (igraph::ecount(g) > 0) {
    gg <- gg + ggraph::geom_edge_link0(ggplot2::aes(edge_width = width, edge_colour = color)) +
      ggraph::scale_edge_width_identity() +
      ggraph::scale_edge_colour_identity()
  }

  vdf <- igraph::as_data_frame(g, what = "vertices")
  vdf$x <- lay_df$x
  vdf$y <- lay_df$y
  # Draw big nodes last so small ones aren't hidden underneath.
  vdf <- vdf[order(vdf$size), , drop = FALSE]

  show_legend <- legend && !is.null(leg) && !is.null(leg$legend)
  if (show_legend && leg$type == "categorical") {
    vdf$.group <- names(leg$legend)[match(vdf$color, leg$legend)]
    vdf$.group[is.na(vdf$.group)] <- NA
    gg <- gg + ggplot2::geom_point(
      data = vdf,
      ggplot2::aes(x = x, y = y, size = size / 2.2, fill = .group),
      shape = 21, colour = vdf$frame.color, stroke = 0.3
    ) + ggplot2::scale_fill_manual(
      values = stats::setNames(unname(leg$legend), names(leg$legend)),
      breaks = names(leg$legend), name = leg$title, na.value = "#E0E0E0"
    ) + ggplot2::guides(fill = ggplot2::guide_legend(override.aes = list(size = 4)))
  } else if (show_legend && leg$type == "continuous") {
    vdf$.value <- igraph::vertex_attr(g, leg$attr)[order(igraph::V(g)$size)]
    gg <- gg + ggplot2::geom_point(
      data = vdf,
      ggplot2::aes(x = x, y = y, size = size / 2.2, fill = .value),
      shape = 21, colour = vdf$frame.color, stroke = 0.3
    ) + ggplot2::scale_fill_gradientn(colours = leg$legend, limits = leg$range, name = leg$title)
  } else {
    gg <- gg + ggplot2::geom_point(
      data = vdf,
      ggplot2::aes(x = x, y = y, size = size / 2.2),
      shape = 21, fill = vdf$color, colour = vdf$frame.color, stroke = 0.3
    )
  }

  lab <- vdf[!is.na(vdf$label) & nzchar(vdf$label), , drop = FALSE]
  if (nrow(lab) > 0) {
    gg <- gg + ggrepel::geom_text_repel(
      data = lab,
      ggplot2::aes(x = x, y = y, label = label),
      size = label_size, colour = "#212121",
      bg.colour = "white", bg.r = 0.15,
      point.size = lab$size / 2.2,
      box.padding = 0.5, force = 1.5, min.segment.length = 0.1,
      segment.colour = "#616161", segment.size = 0.25,
      max.overlaps = max_overlaps, seed = seed
    )
  }

  gg + ggplot2::scale_size_identity() +
    ggplot2::coord_equal(clip = "off") +
    ggraph::theme_graph(base_family = "sans") +
    ggplot2::labs(title = title, subtitle = subtitle) +
    ggplot2::theme(legend.position = if (show_legend) "right" else "none")
}

.plot_igraph <- function(g, lay, leg, legend, label_size, title, ...) {
  old <- graphics::par(mar = c(0.5, 0.5, if (is.null(title)) 0.5 else 2, 0.5))
  on.exit(graphics::par(old))
  igraph::plot.igraph(g,
    layout = lay,
    vertex.label.cex = label_size / 3.5,
    vertex.label.color = "#212121",
    vertex.label.family = "sans",
    vertex.label.dist = 0.6,
    vertex.label.degree = -pi / 2,
    edge.arrow.size = 0.2,
    main = title,
    ...
  )
  if (legend && !is.null(leg) && !is.null(leg$legend)) {
    if (leg$type == "categorical") {
      graphics::legend("topright",
        legend = names(leg$legend), pt.bg = unname(leg$legend),
        pch = 21, col = .shade(unname(leg$legend), 0.7), pt.cex = 1.4,
        bty = "n", title = leg$title, cex = 0.8
      )
    } else {
      at <- pretty(leg$range, 4)
      at <- at[at >= leg$range[1] & at <= leg$range[2]]
      pos <- 1 + floor((at - leg$range[1]) / diff(leg$range) * (length(leg$legend) - 1))
      graphics::legend("topright",
        legend = at, fill = leg$legend[pos],
        bty = "n", title = leg$title, cex = 0.8
      )
    }
  }
  invisible(g)
}

#' Write a styled graph as GraphML that Gephi shows with its styling intact
#'
#' Gephi's GraphML importer recognizes vertex attributes named `r`, `g`, `b`
#' (color), `size`, `x`, `y`, and `label`. This converts [style_graph()]'s
#' `color`/`size`/`label` (and an optional layout) into those, drops
#' attributes GraphML can't store (lists), and writes the file, so a graph
#' styled once in R opens in Gephi already colored, sized, labeled, and laid
#' out.
#'
#' @param g A graph, ideally styled with [style_graph()].
#' @param file Output path (`.graphml`).
#' @param layout Optional layout matrix (or [layout_network()] method) to
#'   store as `x`/`y`.
#' @param all_labels Write labels for every vertex (`TRUE`, default — Gephi
#'   lets you toggle and size labels interactively) rather than only the
#'   `label_top_n` chosen in [style_graph()].
#' @return `file`, invisibly.
#' @export
write_gephi_graphml <- function(g, file, layout = NULL, all_labels = TRUE) {
  va <- igraph::vertex_attr_names(g)
  if ("color" %in% va) {
    rgbm <- grDevices::col2rgb(igraph::V(g)$color)
    igraph::V(g)$r <- as.integer(rgbm[1, ])
    igraph::V(g)$g <- as.integer(rgbm[2, ])
    igraph::V(g)$b <- as.integer(rgbm[3, ])
  }
  if (all_labels) {
    # Fill in the labels style_graph() hid (label_top_n) with full-length
    # "Surname Year" labels; labels it already chose are kept as-is.
    full <- igraph::V(style_graph(g,
      color_by = NULL, size_by = NULL,
      label_top_n = Inf, label_width = 1000
    ))$label
    cur <- if ("label" %in% va) igraph::V(g)$label else rep(NA_character_, igraph::vcount(g))
    cur[is.na(cur)] <- full[is.na(cur)]
    igraph::V(g)$label <- cur
  }
  if ("label" %in% igraph::vertex_attr_names(g)) {
    lab <- igraph::V(g)$label
    lab[is.na(lab)] <- ""
    igraph::V(g)$label <- gsub("\n", " ", lab)
  }
  if (!is.null(layout)) {
    lay <- if (is.matrix(layout)) layout else layout_network(g, layout)
    igraph::V(g)$x <- lay[, 1]
    igraph::V(g)$y <- lay[, 2]
  }
  # GraphML has no list type, and igraph's plotting-only attributes are noise.
  for (a in igraph::vertex_attr_names(g)) {
    if (is.list(igraph::vertex_attr(g, a)) || a %in% c("color", "frame.color")) {
      g <- igraph::delete_vertex_attr(g, a)
    }
  }
  for (a in igraph::edge_attr_names(g)) {
    if (is.list(igraph::edge_attr(g, a)) || a == "color") {
      g <- igraph::delete_edge_attr(g, a)
    }
  }
  for (a in igraph::graph_attr_names(g)) {
    g <- igraph::delete_graph_attr(g, a)
  }
  igraph::write_graph(g, file, format = "graphml")
  invisible(file)
}
