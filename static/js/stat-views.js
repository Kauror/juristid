/* Statistika blocks: the view switch and the masonry grid (KO 17.12.2026).
 *
 * Every view of a block — Tabel, Tulbad, Sektor, Joon, Virnas, Kõrvuti — is
 * already in the page, drawn on the server (templates/reporting/_composition,
 * _trend, _matrix). A button here only shows one pane and hides the others,
 * and the choice is remembered per metric in localStorage, so «Teemad
 * vastutaja kaupa» opens as a ring on every visit once somebody chose it.
 * Without script the switch stays hidden and the table is what shows.
 *
 * The grid: each block spans as many 8px rows as it is tall, so a short block
 * sits directly under the one above it instead of under the tallest block of
 * the row. DOM order — and so reading and Tab order — does not change. A
 * ResizeObserver refits a block whenever its height changes: a view switched,
 * a window resized, a font loaded. Without script the grid is a plain grid. */
(function () {
  "use strict";

  var PREFIX = "statistika.vaade.";
  var ROW = 8;

  function remembered(key) {
    try {
      return window.localStorage.getItem(PREFIX + key);
    } catch (error) {
      return null;
    }
  }

  function remember(key, view) {
    try {
      window.localStorage.setItem(PREFIX + key, view);
    } catch (error) {
      /* Private mode or storage full: the choice lasts this page only. */
    }
  }

  function show(block, view) {
    var panes = block.querySelectorAll("[data-statview-pane]");
    var found = false;
    panes.forEach(function (pane) {
      if (pane.closest("[data-statview]") !== block) return;
      if (pane.getAttribute("data-statview-pane") === view) found = true;
    });
    if (!found) return false;
    panes.forEach(function (pane) {
      if (pane.closest("[data-statview]") !== block) return;
      pane.hidden = pane.getAttribute("data-statview-pane") !== view;
    });
    block.querySelectorAll("[data-statview-show]").forEach(function (button) {
      button.setAttribute(
        "aria-pressed",
        button.getAttribute("data-statview-show") === view ? "true" : "false"
      );
    });
    return true;
  }

  var observer =
    "ResizeObserver" in window
      ? new window.ResizeObserver(function (entries) {
          entries.forEach(function (entry) {
            fit(entry.target);
          });
        })
      : null;

  function fit(item) {
    var style = window.getComputedStyle(item);
    var gap = parseFloat(style.marginBottom) || 0;
    var height = item.getBoundingClientRect().height;
    item.style.gridRowEnd = "span " + Math.max(1, Math.ceil((height + gap) / ROW));
  }

  function init(root) {
    root.querySelectorAll("[data-statview]").forEach(function (block) {
      if (block.hasAttribute("data-statview-ready")) return;
      block.setAttribute("data-statview-ready", "");
      var switcher = block.querySelector("[data-statview-switch]");
      if (!switcher) return;
      switcher.hidden = false;
      var saved = remembered(block.getAttribute("data-statview"));
      if (saved) show(block, saved);
    });
    if (!observer) return;
    root.querySelectorAll(".statmasonry").forEach(function (grid) {
      if (grid.classList.contains("statmasonry--on")) return;
      grid.classList.add("statmasonry--on");
      Array.prototype.forEach.call(grid.children, function (item) {
        fit(item);
        observer.observe(item);
      });
    });
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-statview-show]");
    if (!button) return;
    var block = button.closest("[data-statview]");
    if (!block) return;
    var view = button.getAttribute("data-statview-show");
    if (show(block, view)) remember(block.getAttribute("data-statview"), view);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      init(document);
    });
  } else {
    init(document);
  }
  document.addEventListener("htmx:afterSettle", function (event) {
    init(event.target || document);
  });
})();
