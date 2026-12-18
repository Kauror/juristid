/* Statistika blocks: the view switch and the masonry grid (KO 17.12.2026).
 *
 * Every view of a block — Tabel, Tulbad, Sektor, Joon, Virnas, Kõrvuti — is
 * already in the page, drawn on the server (templates/reporting/_composition,
 * _trend, _matrix). A button here only shows one pane and hides the others.
 *
 * The choice is remembered per person on the server (KO 18.12.2026, docs/adr/
 * 0262), so «Teemad vastutaja kaupa» opens as a ring on every visit and every
 * device once its reader chose the ring. The page carries the person's saved
 * views (`#statview-saved`, `{% chart_views %}`); a click posts the new one to
 * the endpoint the page names (`statview-endpoint`). One request per block at a
 * time and the last choice wins, as for remembered accordions. A choice kept
 * in this browser before the server kept them (localStorage) is moved to the
 * server once. Without script the switch stays hidden and the default shows.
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
  var meta = document.querySelector('meta[name="statview-endpoint"]');
  var endpoint = meta ? meta.getAttribute("content") : null;
  var saved = null;
  var wanted = {};
  var inFlight = {};

  function savedViews() {
    if (saved) return saved;
    saved = {};
    var node = document.getElementById("statview-saved");
    if (node) {
      try {
        saved = JSON.parse(node.textContent) || {};
      } catch (error) {
        saved = {};
      }
    }
    return saved;
  }

  function local(key) {
    try {
      return window.localStorage.getItem(PREFIX + key);
    } catch (error) {
      return null;
    }
  }

  function forgetLocal(key) {
    try {
      window.localStorage.removeItem(PREFIX + key);
    } catch (error) {
      /* Nothing to forget. */
    }
  }

  function remembered(key) {
    var views = savedViews();
    if (Object.prototype.hasOwnProperty.call(views, key)) return views[key];
    return local(key);
  }

  function send(key) {
    if (inFlight[key] || !Object.prototype.hasOwnProperty.call(wanted, key)) return;
    var field = document.querySelector('input[name="csrfmiddlewaretoken"]');
    var csrf = field ? field.value : "";
    var view = wanted[key];
    delete wanted[key];
    inFlight[key] = true;
    var body = new URLSearchParams();
    body.append("key", key);
    body.append("view", view);
    body.append("csrfmiddlewaretoken", csrf);
    fetch(endpoint, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      redirect: "manual",
      keepalive: true,
      headers: { "X-CSRFToken": csrf },
    })
      .then(function (response) {
        if (response.status === 204) {
          savedViews()[key] = view;
          forgetLocal(key);
        }
      })
      .catch(function () {
        /* Not kept: the view still shows on this page. */
      })
      .then(function () {
        inFlight[key] = false;
        send(key);
      });
  }

  function remember(key, view) {
    if (!endpoint) return;
    var pending = inFlight[key] || Object.prototype.hasOwnProperty.call(wanted, key);
    if (savedViews()[key] === view && !pending) return;
    wanted[key] = view;
    send(key);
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
      var key = block.getAttribute("data-statview");
      var view = remembered(key);
      if (view && show(block, view) && savedViews()[key] !== view) {
        // Kept only in this browser so far: keep it for the person instead.
        remember(key, view);
      }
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
