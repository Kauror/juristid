/* «Minu statistika töölaud» (docs/adr/0281): where each tile stands, and each change to it.
 *
 * Placing. The board has three columns (two in a middling window, one on a phone) and a tile
 * takes one, two or three of them. Tiles are placed in their saved order, each at the highest
 * place it fits, so a later small tile fills a gap an earlier wide one left. A gap nothing fits
 * is closed by the tile above it growing. The markup keeps the saved order, so reading and Tab
 * order do too. A tile's place depends only on the tiles before it, and tiles load in that
 * order, so one that has loaded keeps its place while the later ones arrive.
 *
 * Changing. Every button is a real submit that works without this file. Here the press is
 * answered in place: the server says 204, then the page is changed. A refusal falls back to the
 * ordinary submit, whose answer the person sees. A change that was saved, or may have been, is
 * never sent again: when its answer is lost or the page cannot follow it, the page is reloaded.
 * So it is when the tile is no longer there, taken off in another window.
 *
 * The same file serves «Lisa statistika töölauale» on the other Statistika tabs. */
(function () {
  "use strict";

  var ROW = 8;
  var BORDERS = 2;
  var HEADERS = { "X-Toolaud": "1" };

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      redirect: "manual",
      headers: HEADERS,
    });
  }

  /* `done` changes the page after a 204; `refused` gets every other answer. */
  function send(url, body, done, refused) {
    post(url, body)
      .then(function (response) {
        if (response.status === 404) return window.location.reload();
        return response.status === 204 ? done() : refused(response);
      })
      .catch(function () {
        window.location.reload();
      });
  }

  /* -- «Lisa statistika töölauale» ----------------------------------------- */

  document.addEventListener("submit", function (event) {
    var form = event.target.closest && event.target.closest("form[data-board-add]");
    if (!form) return;
    event.preventDefault();
    var button = form.querySelector("button");
    if (button.getAttribute("aria-disabled") === "true") return;
    button.setAttribute("aria-disabled", "true");
    send(
      form.action,
      new FormData(form),
      function () {
        var link = document.createElement("a");
        link.className = "boardadd boardadd--on";
        link.href = form.getAttribute("data-board-add");
        link.textContent = "Töölaual";
        var name = button.querySelector(".visually-hidden");
        if (name) link.appendChild(name.cloneNode(true));
        form.replaceWith(link);
        link.focus({ preventScroll: true });
      },
      function (response) {
        if (response.status !== 409) {
          form.submit();
          return null;
        }
        return response.text().then(function (text) {
          button.removeAttribute("aria-disabled");
          var said = form.querySelector("[role=status]");
          if (!said) {
            said = document.createElement("span");
            said.className = "boardadd__full";
            said.setAttribute("role", "status");
            form.appendChild(said);
          }
          said.textContent = text;
        });
      }
    );
  });

  /* -- «Peida» on a suggestion ---------------------------------------------- */

  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-board-hide]");
    if (!button || button.hasAttribute("data-board-native")) return;
    event.preventDefault();
    var body = new FormData(document.getElementById("board-form"));
    body.append(button.name, button.value);
    send(
      button.formAction,
      body,
      function () {
        var item = button.closest("[data-board-hint]");
        var row = item.closest("[data-board-hints]");
        var next = item.nextElementSibling || item.previousElementSibling;
        item.remove();
        document.querySelector(".board__again").hidden = false;
        if (next) next.querySelector("[data-board-hide]").focus({ preventScroll: true });
        else row.remove();
      },
      function () {
        button.setAttribute("data-board-native", "");
        button.click();
      }
    );
  });

  /* -- the board ------------------------------------------------------------ */

  var board = document.querySelector("[data-board]");
  if (!board) return;

  function tiles() {
    return Array.prototype.slice.call(board.querySelectorAll("[data-board-tile]"));
  }

  function columns() {
    return window.getComputedStyle(board).gridTemplateColumns.split(" ").length;
  }

  function place() {
    var count = columns();
    var gap = parseFloat(window.getComputedStyle(board).columnGap) || 0;
    var placed = [];

    function sharesColumn(item, from, wide) {
      return item.column < from + wide && from < item.column + item.wide;
    }

    tiles().forEach(function (tile) {
      var wide = Math.min(parseInt(tile.getAttribute("data-width"), 10) || 1, count);
      var rows = Math.ceil((tile.firstElementChild.offsetHeight + BORDERS + gap) / ROW);
      // A tile can stand at the top or right under one already placed.
      var tops = placed
        .map(function (item) {
          return item.top + item.rows;
        })
        .concat(0)
        .sort(function (a, b) {
          return a - b;
        });
      var found = null;
      for (var t = 0; t < tops.length && !found; t += 1) {
        for (var from = 0; from + wide <= count && !found; from += 1) {
          var taken = placed.some(function (item) {
            return (
              sharesColumn(item, from, wide) &&
              item.top < tops[t] + rows &&
              tops[t] < item.top + item.rows
            );
          });
          if (!taken) found = { tile: tile, column: from, wide: wide, top: tops[t], rows: rows };
        }
      }
      placed.push(found);
    });

    // What is still open between two tiles, the upper one grows into.
    placed.forEach(function (item) {
      var below = placed
        .filter(function (other) {
          return other.top >= item.top + item.rows && sharesColumn(other, item.column, item.wide);
        })
        .map(function (other) {
          return other.top;
        });
      if (below.length) item.rows = Math.min.apply(null, below) - item.top;
      item.tile.style.gridColumn = item.column + 1 + " / span " + item.wide;
      item.tile.style.gridRow = item.top + 1 + " / span " + item.rows;
    });
  }

  /* The month names under a narrow tile's columns and the figures over them: every second, third …
     shows, until none runs into the next. stat-views.js does the same for a drawn chart; each
     column's own text says it all. */
  function thinColumns() {
    board.querySelectorAll(".statcols").forEach(function (columns) {
      thin(columns.querySelectorAll(".statcol__label"), true);
      thin(columns.querySelectorAll(".statcol__value"), false);
    });
  }

  function thin(texts, onlyWritten) {
    var range = document.createRange();
    var labels = Array.prototype.filter.call(texts, function (label) {
      label.style.visibility = "";
      return !onlyWritten || label.textContent.trim();
    });
    if (labels.length < 2) return;
    var widest = 0;
    labels.forEach(function (label) {
      range.selectNodeContents(label);
      widest = Math.max(widest, range.getBoundingClientRect().width);
    });
    var first = labels[0].parentElement.getBoundingClientRect().left;
    var apart = labels[1].parentElement.getBoundingClientRect().left - first;
    if (apart <= 0) return; // the pane is not the one shown
    var step = Math.ceil((widest + 4) / apart);
    labels.forEach(function (label, index) {
      if (index % step) label.style.visibility = "hidden";
    });
  }

  var waiting = false;
  function placeSoon() {
    if (waiting) return;
    waiting = true;
    window.requestAnimationFrame(function () {
      waiting = false;
      thinColumns();
      place();
      keepFreshInView();
    });
  }

  if ("ResizeObserver" in window) {
    board.classList.add("board--placed");
    var watcher = new window.ResizeObserver(placeSoon);
    watcher.observe(board);
    tiles().forEach(function (tile) {
      watcher.observe(tile.firstElementChild);
    });
    place();
  }

  /* «Proovi uuesti.» goes with the answer it asked for: the keyboard stays on the tile. */
  board.addEventListener("htmx:afterSettle", function (event) {
    var asked = event.detail.requestConfig && event.detail.requestConfig.elt;
    if (!asked || !asked.classList.contains("board__retry")) return;
    var tile = event.target.closest("[data-board-tile]");
    if (tile) tile.querySelector(".board__menu > summary").focus({ preventScroll: true });
  });

  /* A tile whose read broke off (the server failed, or the connection) says so where its figures
     would be, and can be asked again; the tiles after it load on. app.js tells the rest: a
     sign-in that has run out needs its link, not another try. */
  function failed(event) {
    var status = event.detail.xhr ? event.detail.xhr.status : 0;
    if (status > 0 && status < 500) return;
    var tile = event.target.closest("[data-board-tile]");
    if (!tile) return;
    event.stopPropagation();
    var body = tile.querySelector(".board__body");
    var said = document.createElement("p");
    said.className = "statpanel__empty";
    said.setAttribute("role", "status");
    said.textContent = "Sisu laadimine ebaõnnestus. ";
    var again = document.createElement("button");
    again.type = "button";
    again.className = "board__retry";
    again.textContent = "Proovi uuesti.";
    again.setAttribute("hx-get", body.getAttribute("hx-get"));
    again.setAttribute("hx-target", "closest .board__body");
    again.setAttribute("hx-swap", "innerHTML");
    said.appendChild(again);
    var held = body.contains(document.activeElement);
    body.replaceChildren(said);
    window.htmx.process(again);
    if (held) again.focus({ preventScroll: true });
  }
  ["htmx:responseError", "htmx:sendError", "htmx:timeout"].forEach(function (name) {
    board.addEventListener(name, failed);
  });

  /* -- changes --------------------------------------------------------------- */

  function closeMenus(tile) {
    tile.querySelectorAll("details[data-uxpopover][open]").forEach(function (menu) {
      menu.open = false;
    });
  }

  function ends() {
    var all = tiles();
    all.forEach(function (tile, index) {
      tile.querySelector('[data-board-act="suund"][value="ette"]').disabled = index === 0;
      tile.querySelector('[data-board-act="suund"][value="taha"]').disabled =
        index === all.length - 1;
    });
  }

  var changes = {
    laius: function (tile, button) {
      tile.setAttribute("data-width", button.value);
      tile.querySelectorAll('[data-board-act="laius"]').forEach(function (each) {
        each.setAttribute("aria-pressed", each === button ? "true" : "false");
      });
    },
    suund: function (tile, button) {
      var other = button.value === "ette" ? tile.previousElementSibling : tile.nextElementSibling;
      if (!other) return;
      // The neighbour moves, so the tile in hand keeps its focus and its open menu.
      if (button.value === "ette") tile.after(other);
      else tile.before(other);
      ends();
      closeMenus(tile);
      tile.querySelector(".board__menu > summary").focus({ preventScroll: true });
    },
    eemalda: function (tile) {
      var next = tile.nextElementSibling || tile.previousElementSibling;
      if (!next) {
        // The empty board is the server's to draw.
        window.location.assign(window.location.pathname);
        return;
      }
      var key = tile.getAttribute("data-key");
      tile.remove();
      ends();
      if (key) {
        document.querySelectorAll(".board__additem").forEach(function (item) {
          if (item.value !== key) return;
          item.disabled = false;
          item.querySelector(".board__addstate").hidden = true;
        });
      }
      next.querySelector(".board__menu > summary").focus({ preventScroll: true });
    },
  };

  board.addEventListener("click", function (event) {
    var button = event.target.closest("[data-board-act]");
    if (!button || button.hasAttribute("data-board-native")) return;
    event.preventDefault();
    var tile = button.closest("[data-board-tile]");
    var body = new FormData(document.getElementById("board-form"));
    if (button.name) body.append(button.name, button.value);
    send(
      button.formAction,
      body,
      function () {
        changes[button.getAttribute("data-board-act")](tile, button);
        place();
        if (tile.isConnected) tile.scrollIntoView({ block: "nearest" });
      },
      function () {
        button.setAttribute("data-board-native", "");
        button.click();
      }
    );
  });

  /* A saved answer's period: saved, then its figures are read again for the new span. */
  board.addEventListener("submit", function (event) {
    var form = event.target.closest("form[data-board-period]");
    if (!form) return;
    var button = event.submitter;
    if (!button || button.hasAttribute("data-board-native")) return;
    event.preventDefault();
    var body = new FormData(form);
    body.append(button.name, button.value);
    var tile = form.closest("[data-board-tile]");
    send(
      form.action,
      body,
      function () {
        form.querySelectorAll("[aria-pressed]").forEach(function (each) {
          each.setAttribute("aria-pressed", each === button ? "true" : "false");
          each.classList.toggle("is-active", each === button);
        });
        form.querySelector("[data-board-own]").open = false;
        form.querySelector("[data-board-own] > summary").classList.toggle("is-active", !!button.value);
        closeMenus(tile);
        tile.querySelector(".board__menu > summary").focus({ preventScroll: true });
        var figures = tile.querySelector(".board__body");
        window.htmx.ajax("GET", figures.getAttribute("hx-get"), {
          source: figures,
          target: figures,
          swap: "innerHTML",
        });
      },
      function () {
        button.setAttribute("data-board-native", "");
        form.requestSubmit(button);
      }
    );
  });

  function nameTile(tile, name) {
    tile.querySelector(".board__title").textContent = name;
    tile.querySelectorAll("[data-board-name]").forEach(function (each) {
      each.textContent = name;
    });
  }

  board.addEventListener("submit", function (event) {
    var form = event.target.closest("form[data-board-rename]");
    if (!form) return;
    event.preventDefault();
    var details = form.closest("details");
    send(
      form.action,
      new FormData(form),
      function () {
        var name = form.nimi.value.trim().replace(/\s+/g, " ") || form.getAttribute("data-default");
        form.nimi.value = name;
        form.nimi.defaultValue = name;
        nameTile(form.closest("[data-board-tile]"), name);
        details.open = false;
        details.querySelector("summary").focus({ preventScroll: true });
      },
      function () {
        form.submit();
      }
    );
  });

  board.querySelectorAll(".board__rename").forEach(function (details) {
    var field = details.querySelector("input[name=nimi]");
    details.addEventListener("toggle", function () {
      if (!details.open) {
        field.value = field.defaultValue; // closed without saving
        return;
      }
      field.focus({ preventScroll: true });
      field.select();
    });
    field.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      details.open = false;
      details.querySelector("summary").focus({ preventScroll: true });
    });
  });
  var fresh = board.querySelector(".board__rename[open] input[name=nimi]");
  /* The tiles before a new one fill in first and push it down: it stays in view, its name
     being typed, until its own figures are there. */
  function keepFreshInView() {
    if (!fresh || document.activeElement !== fresh) return;
    var tile = fresh.closest("[data-board-tile]");
    tile.scrollIntoView({ block: "center" });
    if (tile.querySelector(".board__body").firstElementChild) fresh = null;
  }
  if (fresh) {
    fresh.focus({ preventScroll: true });
    fresh.select();
    keepFreshInView();
    // A reload or Back is an ordinary visit: the field does not open again.
    window.history.replaceState(null, "", window.location.pathname);
  }
})();
