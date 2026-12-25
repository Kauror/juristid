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
 * a window resized, a font loaded. Without script the grid is a plain grid.
 *
 * The drawings (KO 20.12.2026): each chart SVG is drawn on the server in a
 * 720-unit frame (`data-stretch="<left> <right>"` names its fixed margins).
 * Where its panel is wider, the viewBox is widened to the drawn width and
 * every x between the margins is spread across it, so the plot fills the
 * panel while text, dots and the height keep their size. Narrower than the
 * frame, the drawing scales down as before — except on a tile of «Minu
 * statistika töölaud» (docs/adr/0281), a third of the page wide: there the plot
 * is narrowed the same way, the text keeps its size, and labels that would run
 * into each other are left out evenly.
 *
 * A tile keeps its own view, apart from the block's page: it carries it
 * (`data-statview-saved`) and names where it is saved (`data-statview-endpoint`). */
(function () {
  "use strict";

  var PREFIX = "statistika.vaade.";
  var ROW = 8;
  var NARROWEST = 260;
  var meta = document.querySelector('meta[name="statview-endpoint"]');
  var endpoint = meta ? meta.getAttribute("content") : null;
  var saved = null;
  var wanted = {};
  var inFlight = {};
  var ownEndpoint = {};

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
    fetch(ownEndpoint[key] || endpoint, {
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
    if (!ownEndpoint[key] && !endpoint) return;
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

  /* -- stretching the drawings to their panel --------------------------- */

  var stretchState = typeof WeakMap === "function" ? new WeakMap() : null;

  function numberAttr(node, name) {
    var value = node.getAttribute(name);
    return value === null ? null : parseFloat(value);
  }

  function stretchSetup(svg) {
    var box = (svg.getAttribute("viewBox") || "").split(/[\s,]+/).map(parseFloat);
    var margins = (svg.getAttribute("data-stretch") || "").split(/\s+/).map(parseFloat);
    if (box.length !== 4 || isNaN(box[2]) || isNaN(margins[0]) || isNaN(margins[1])) return null;
    var nodes = [];
    svg.querySelectorAll("*").forEach(function (node) {
      var entry = { node: node };
      ["x", "x1", "x2", "cx", "width"].forEach(function (name) {
        var value = numberAttr(node, name);
        if (value !== null && !isNaN(value)) entry[name] = value;
      });
      if (node.tagName.toLowerCase() === "polyline") {
        entry.points = (node.getAttribute("points") || "")
          .trim()
          .split(/\s+/)
          .filter(Boolean)
          .map(function (pair) {
            return pair.split(",").map(parseFloat);
          });
      }
      nodes.push(entry);
    });
    return {
      width: box[2],
      height: box[3],
      left: margins[0],
      right: margins[1],
      nodes: nodes,
      drawn: box[2],
    };
  }

  function stretch(svg) {
    if (!stretchState) return;
    var state = stretchState.get(svg);
    if (state === undefined) {
      state = stretchSetup(svg);
      stretchState.set(svg, state);
    }
    if (!state) return;
    var pixels = svg.getBoundingClientRect().width;
    if (!pixels) return; // In a hidden pane: fitted when it is shown.
    var onTile = svg.closest("[data-board-tile]");
    var target = Math.max(onTile ? NARROWEST : state.width, Math.round(pixels));
    if (target === state.drawn) {
      if (onTile) thinLabels(svg);
      return;
    }
    state.drawn = target;
    var left = state.left;
    var right = state.width - state.right;
    var factor = (target - state.left - state.right) / (right - left);
    var shift = target - state.width;
    function at(x) {
      if (x <= left) return x;
      if (x >= right) return x + shift;
      return left + (x - left) * factor;
    }
    function fmt(value) {
      return String(Math.round(value * 10) / 10);
    }
    state.nodes.forEach(function (entry) {
      var node = entry.node;
      if (entry.x !== undefined) {
        node.setAttribute("x", fmt(at(entry.x)));
        if (entry.width !== undefined) {
          node.setAttribute("width", fmt(Math.max(at(entry.x + entry.width) - at(entry.x), 0)));
        }
      }
      if (entry.cx !== undefined) node.setAttribute("cx", fmt(at(entry.cx)));
      if (entry.x1 !== undefined) node.setAttribute("x1", fmt(at(entry.x1)));
      if (entry.x2 !== undefined) node.setAttribute("x2", fmt(at(entry.x2)));
      if (entry.points) {
        node.setAttribute(
          "points",
          entry.points
            .map(function (pair) {
              return fmt(at(pair[0])) + "," + fmt(pair[1]);
            })
            .join(" ")
        );
      }
    });
    svg.setAttribute("viewBox", "0 0 " + target + " " + state.height);
    if (onTile) thinLabels(svg);
  }

  /* On a narrow tile: of the labels centred under or over a plot, every second,
     third … is hidden until the rest stand clear of each other. The first always
     shows. The values themselves are in each mark's title and in the table view. */
  function thinLabels(svg) {
    [".trend__tick", ".statview__value"].forEach(function (kind) {
      var labels = Array.prototype.filter.call(svg.querySelectorAll("text" + kind), function (label) {
        label.style.display = "";
        return label.getAttribute("text-anchor") === "middle";
      });
      if (labels.length < 2) return;
      var widest = 0;
      labels.forEach(function (label) {
        widest = Math.max(widest, label.getComputedTextLength());
      });
      var apart = Math.abs(numberAttr(labels[1], "x") - numberAttr(labels[0], "x"));
      var step = apart ? Math.ceil((widest + 4) / apart) : 1;
      labels.forEach(function (label, index) {
        if (index % step) label.style.display = "none";
      });
    });
  }

  var stretcher =
    "ResizeObserver" in window
      ? new window.ResizeObserver(function (entries) {
          entries.forEach(function (entry) {
            stretch(entry.target);
          });
        })
      : null;

  function initStretch(root) {
    if (!stretcher || !stretchState) return;
    root.querySelectorAll("svg[data-stretch]").forEach(function (svg) {
      if (stretchState.has(svg)) return;
      stretch(svg);
      stretcher.observe(svg);
    });
  }

  function init(root) {
    initStretch(root);
    root.querySelectorAll("[data-statview]").forEach(function (block) {
      if (block.hasAttribute("data-statview-ready")) return;
      block.setAttribute("data-statview-ready", "");
      var switcher = block.querySelector("[data-statview-switch]");
      if (!switcher) return;
      switcher.hidden = false;
      var key = block.getAttribute("data-statview");
      if (block.hasAttribute("data-statview-endpoint")) {
        ownEndpoint[key] = block.getAttribute("data-statview-endpoint");
        savedViews()[key] = block.getAttribute("data-statview-saved");
      }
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
