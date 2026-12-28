/* «Minu statistika töölaud» (docs/adr/0281): where each tile stands, and each change to it.
 *
 * Placing. The small tiles, one number each, stand on top in rows of four or five, as the person
 * chose (three in a middling window, two on a phone). Under them the board has three columns (two,
 * one) and a tile takes one, two or three of them. These are placed in their saved order, each at the highest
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
 * Editing. The settings show once the pen is pressed (docs/adr/0281 §16); a tile can then be
 * picked up and put down elsewhere. While it is held, the others stand as they would after it;
 * the markup changes, and the server is told, when it is put down.
 *
 * The same file serves «Lisa enda statistika lauale» on the other Statistika tabs. */
(function () {
  "use strict";

  var ROW = 8;
  var NEAR = Math.round(32 / ROW);
  var BORDERS = 2;
  var UNITS = 60; // the grid's own columns: thirds, quarters and fifths are all whole ones
  var HEADERS = { "X-Toolaud": "1" };

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      redirect: "manual",
      keepalive: true, // sent also when the page is left at that moment
      headers: HEADERS,
    });
  }

  /* `done` changes the page after a 204; `refused` gets every other answer. One change is sent
     after the other is answered, so the server saves them in the order they were made. */
  var last = Promise.resolve();
  function send(url, body, done, refused) {
    last = last
      .then(function () {
        return post(url, body);
      })
      .then(function (response) {
        if (response.status === 404) return again();
        return response.status === 204 ? done() : refused(response);
      })
      .catch(again);
  }

  /* The page is read again, and nothing more is sent from this one. */
  function again() {
    window.location.reload();
    return new Promise(function () {});
  }

  /* -- «Lisa enda statistika lauale» ----------------------------------------- */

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
        var menu = form.closest("details");
        var name = "Töölaual";
        var link = document.createElement("a");
        link.className = "boardpen boardpen--on";
        link.href = form.getAttribute("data-board-add");
        link.title = name;
        link.appendChild(menu.querySelector("summary svg").cloneNode(true));
        var said = document.createElement("span");
        said.className = "visually-hidden";
        said.textContent = name + ": " + form.getAttribute("data-board-label");
        link.appendChild(said);
        menu.replaceWith(link);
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

  /* -- the pen --------------------------------------------------------------- */

  var page = document.getElementById("board-page");

  function editing() {
    return page.hasAttribute("data-editing");
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("[data-board-edit]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.button) return;
    event.preventDefault();
    var on = link.getAttribute("data-board-edit");
    page.toggleAttribute("data-editing", !!on);
    document.querySelectorAll('#board-page input[name="muuda"]').forEach(function (field) {
      field.value = on;
    });
    window.history.replaceState(null, "", link.href);
    document.querySelector('[data-board-edit="' + (on ? "" : "1") + '"]').focus();
    if (on) document.body.dispatchEvent(new CustomEvent("boardedit"));
  });

  /* -- the board ------------------------------------------------------------ */

  var board = document.querySelector("[data-board]");
  if (!board) return;

  /* The order the board is drawn in while a tile is held; else null, and the markup's holds. */
  var trial = null;

  function tiles() {
    if (trial) return trial;
    return Array.prototype.slice.call(board.querySelectorAll("[data-board-tile]"));
  }

  function isSmall(tile) {
    return tile.getAttribute("data-width") === "0";
  }

  function inRow(name) {
    return parseInt(window.getComputedStyle(board).getPropertyValue(name), 10);
  }

  function rowsOf(tile) {
    var under = parseFloat(window.getComputedStyle(tile).marginBottom) || 0;
    return Math.ceil((tile.firstElementChild.offsetHeight + BORDERS + under) / ROW);
  }

  function stand(tile, column, wide, top, rows) {
    tile.style.gridColumn = column + 1 + " / span " + wide;
    tile.style.gridRow = top + 1 + " / span " + rows;
  }

  /* The small tiles, row by row, those of one row as high as its highest. Returns where they end. */
  function placeSmall(small) {
    var count = inRow("--board-row");
    var top = 0;
    for (var from = 0; from < small.length; from += count) {
      var row = small.slice(from, from + count);
      var rows = Math.max.apply(null, row.map(rowsOf));
      row.forEach(function (tile, index) {
        stand(tile, (index * UNITS) / count, UNITS / count, top, rows);
      });
      top += rows;
    }
    return top;
  }

  function place() {
    var all = tiles();
    var start = placeSmall(all.filter(isSmall));
    var count = inRow("--board-columns");
    var placed = [];

    function sharesColumn(item, from, wide) {
      return item.column < from + wide && from < item.column + item.wide;
    }

    all.forEach(function (tile) {
      if (isSmall(tile)) return;
      var wide = Math.min(parseInt(tile.getAttribute("data-width"), 10) || 1, count);
      var rows = rowsOf(tile);
      // A tile can stand under the small ones or right under one already placed.
      var tops = placed
        .map(function (item) {
          return item.top + item.rows;
        })
        .concat(start)
        .sort(function (a, b) {
          return a - b;
        });
      var found = null;
      // Places a line of text apart are one height to the eye: the leftmost of them.
      for (var t = 0; t < tops.length && !(found && tops[t] > found.first + NEAR); t += 1) {
        for (var from = 0; from + wide <= (found ? found.column + wide - 1 : count); from += 1) {
          var taken = placed.some(function (item) {
            return (
              sharesColumn(item, from, wide) &&
              item.top < tops[t] + rows &&
              tops[t] < item.top + item.rows
            );
          });
          if (taken) continue;
          var first = found ? found.first : tops[t];
          found = { tile: tile, column: from, wide: wide, top: tops[t], rows: rows, first: first };
          break;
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
      var unit = UNITS / count;
      stand(item.tile, item.column * unit, item.wide * unit, item.top, item.rows);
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
    if (tile) rest(tile);
  });

  /* Where the keyboard stands on a tile: its menu, or its name when the menu is not shown. */
  function rest(tile) {
    tile
      .querySelector(editing() ? ".board__menu > summary" : ".board__title")
      .focus({ preventScroll: true });
  }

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
    // The tiles it was to bring ask for themselves.
    if (event.target === body && body.hasAttribute("data-board-brings")) {
      body.removeAttribute("data-board-brings");
      body.removeAttribute("hx-vals");
      board.querySelectorAll('.board__body[hx-trigger="boardalone"]').forEach(function (other) {
        window.htmx.trigger(other, "boardalone");
      });
    }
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

  /* The small tiles and those below them each have a first and a last. */
  function ends() {
    var all = tiles();
    function isEnd(tile, neighbour) {
      return !neighbour || isSmall(neighbour) !== isSmall(tile);
    }
    all.forEach(function (tile, index) {
      tile.querySelector('[data-board-act="suund"][value="ette"]').disabled = isEnd(
        tile,
        all[index - 1]
      );
      tile.querySelector('[data-board-act="suund"][value="taha"]').disabled = isEnd(
        tile,
        all[index + 1]
      );
    });
  }

  function setWidth(tile, width) {
    tile.setAttribute("data-width", width);
    tile.querySelectorAll('[data-board-act="laius"]').forEach(function (each) {
      each.setAttribute("aria-pressed", each.value === width ? "true" : "false");
    });
  }

  var changes = {
    laius: function (tile, button) {
      var was = isSmall(tile);
      setWidth(tile, button.value);
      if (was === isSmall(tile)) return;
      // The last of the small ones, or the first below them: the same place in the order.
      var below = tiles().find(function (each) {
        return each !== tile && !isSmall(each);
      });
      board.insertBefore(tile, below || null);
      ends();
      closeMenus(tile);
      rest(tile);
    },
    suund: function (tile, button) {
      var other = button.value === "ette" ? tile.previousElementSibling : tile.nextElementSibling;
      if (!other) return;
      // The neighbour moves, so the tile in hand keeps its focus and its open menu.
      if (button.value === "ette") tile.after(other);
      else tile.before(other);
      ends();
      closeMenus(tile);
      rest(tile);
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
      rest(next);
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

  /* How many small tiles stand in one row. */
  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-board-rowsize]");
    if (!button || button.hasAttribute("data-board-native")) return;
    event.preventDefault();
    var body = new FormData(document.getElementById("board-form"));
    body.append(button.name, button.value);
    send(
      button.formAction,
      body,
      function () {
        document.querySelectorAll("[data-board-rowsize]").forEach(function (each) {
          each.setAttribute("aria-pressed", each === button ? "true" : "false");
        });
        board.setAttribute("data-row", button.value);
        board.querySelectorAll("[data-board-row]").forEach(function (each) {
          each.textContent = button.value;
        });
        place();
      },
      function () {
        button.setAttribute("data-board-native", "");
        button.click();
      }
    );
  });

  /* A tile's own period: saved, then its figures are read again for the new span. */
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
        form.querySelector("[data-board-span]").textContent = span(form, button);
        closeMenus(tile);
        rest(tile);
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

  function span(form, button) {
    if (button.value === "aasta") return form.aasta.value;
    if (button.value !== "vali") return button.textContent;
    return [form.alates.value, form.kuni.value]
      .map(function (day) {
        return day.split("-").reverse().map(Number).join(".");
      })
      .join("–");
  }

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
    window.history.replaceState(null, "", window.location.pathname + "?muuda=1");
  }

  /* -- picking a tile up ------------------------------------------------------ */

  var EDGE = 60; // this near the window's edge, the page scrolls along
  var held = null;

  /* A press on the scrollbar of a table inside a tile scrolls the table. */
  function onScrollbar(event) {
    var box = event.target;
    var frame = box.getBoundingClientRect();
    return (
      (box.scrollWidth > box.clientWidth &&
        box.clientHeight > 0 &&
        event.clientY >= frame.top + box.clientTop + box.clientHeight) ||
      (box.scrollHeight > box.clientHeight &&
        box.clientWidth > 0 &&
        event.clientX >= frame.left + box.clientLeft + box.clientWidth)
    );
  }

  board.addEventListener("pointerdown", function (event) {
    if (held && event.pointerId === held.pointer) putDown(false); // its release was never told
    if (held || event.button || !editing() || !watcher) return;
    var tile = event.target.closest("[data-board-tile]");
    var grip = event.target.closest("[data-board-grip]");
    if (!tile || (event.pointerType !== "mouse" && !grip)) return;
    if (event.target.closest("a, button, input, select, summary, form, .opinionmenu__body")) return;
    if (onScrollbar(event)) return;
    held = {
      tile: tile,
      pointer: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      startX: event.clientX,
      startY: event.clientY,
      moving: false,
    };
  });

  function pickUp() {
    var frame = board.getBoundingClientRect();
    held.moving = true;
    held.order = tiles();
    held.width = held.tile.getAttribute("data-width");
    // Where each stood when the tile was picked up: the pointer is read against these, so the
    // tiles giving way under it do not change what it points at.
    held.boxes = held.order.map(function (tile) {
      return {
        left: tile.offsetLeft,
        top: tile.offsetTop,
        right: tile.offsetLeft + tile.offsetWidth,
        bottom: tile.offsetTop + tile.offsetHeight,
        small: isSmall(tile),
      };
    });
    held.gripX = held.startX - frame.left - held.tile.offsetLeft;
    held.gripY = held.startY - frame.top - held.tile.offsetTop;
    closeMenus(held.tile);
    held.slot = document.createElement("div");
    held.slot.className = "board__slot";
    board.appendChild(held.slot);
    board.classList.add("board--moving");
    held.tile.classList.add("board__tile--held");
    scrollAlong();
  }

  /* Where the held tile would go with the pointer at x, y: its place among the others and whether
     it is small there; or null where nothing changes. Only a number can be small. */
  function target(x, y) {
    var boxes = held.boxes;
    var own = held.order.indexOf(held.tile);
    var number = held.tile.hasAttribute("data-number");
    var over = boxes.findIndex(function (box) {
      return x >= box.left && x < box.right && y >= box.top && y < box.bottom;
    });
    if (over >= 0) {
      if (boxes[over].small && !number) return null;
      // Among its own kind it takes the place of the one it is on; coming from the others, too.
      var before = boxes[over].small !== boxes[own].small && own < over ? 1 : 0;
      return { at: over - before, small: boxes[over].small };
    }
    var small = boxes.filter(function (box) {
      return box.small;
    });
    var last = small[small.length - 1];
    var free = last ? y >= last.top && y < last.bottom && x >= last.right : y < 0;
    if (number && free) {
      return { at: small.length - (boxes[own].small ? 1 : 0), small: true };
    }
    var lowest = Math.max.apply(
      null,
      boxes.map(function (box) {
        return box.bottom;
      })
    );
    return y >= lowest ? { at: boxes.length - 1, small: false } : null;
  }

  function follow() {
    var frame = board.getBoundingClientRect();
    var x = held.x - frame.left;
    var y = held.y - frame.top;
    var tile = held.tile;
    var to = target(x, y);
    if (to && (!held.to || to.at !== held.to.at || to.small !== held.to.small)) {
      held.to = to;
      setWidth(tile, to.small ? "0" : held.width === "0" ? "1" : held.width);
      trial = held.order.filter(function (each) {
        return each !== tile;
      });
      trial.splice(to.at, 0, tile);
      place();
    }
    // A tile that became narrower stays under the pointer.
    var gripX = Math.min(held.gripX, tile.offsetWidth - 12);
    held.slot.style.left = tile.offsetLeft + "px";
    held.slot.style.top = tile.offsetTop + "px";
    held.slot.style.width = tile.offsetWidth + "px";
    held.slot.style.height = tile.offsetHeight + "px";
    tile.style.transform =
      "translate(" +
      (x - gripX - tile.offsetLeft) +
      "px, " +
      (y - held.gripY - tile.offsetTop) +
      "px)";
  }

  function scrollAlong() {
    if (!held || !held.moving) return;
    var by = 0;
    if (held.y < EDGE) by = held.y - EDGE;
    else if (held.y > window.innerHeight - EDGE) by = held.y - window.innerHeight + EDGE;
    if (by) {
      window.scrollBy(0, by / 4);
      follow();
    }
    window.requestAnimationFrame(scrollAlong);
  }

  function putDown(keep) {
    var was = held;
    var order = trial;
    held = null;
    trial = null;
    if (!was || !was.moving) return;
    was.slot.remove();
    was.tile.style.transform = "";
    was.tile.classList.remove("board__tile--held");
    board.classList.remove("board--moving");
    var at = order ? order.indexOf(was.tile) : -1;
    var width = was.tile.getAttribute("data-width");
    if (!keep || at < 0 || (at === was.order.indexOf(was.tile) && width === was.width)) {
      setWidth(was.tile, was.width);
      place();
      return;
    }
    var next = order[at + 1] || null;
    board.insertBefore(was.tile, next);
    ends();
    place();
    var body = new FormData(document.getElementById("board-form"));
    body.append("enne", next ? next.id.replace("plokk-", "") : "");
    if (width !== was.width) body.append("laius", width);
    var address = was.tile.querySelector('[data-board-act="suund"]').formAction;
    send(
      address,
      body,
      function () {},
      function () {
        submit(address, body); // its answer says why, such as that there is no room
      }
    );
  }

  /* The same change as an ordinary submit. */
  function submit(address, body) {
    var form = document.createElement("form");
    form.method = "post";
    form.action = address;
    form.hidden = true;
    body.forEach(function (value, name) {
      var field = document.createElement("input");
      field.type = "hidden";
      field.name = name;
      field.value = value;
      form.appendChild(field);
    });
    document.body.appendChild(form);
    form.submit();
  }

  // With text selected the browser would drag that instead, and take the pointer away.
  board.addEventListener("dragstart", function (event) {
    if (held) event.preventDefault();
  });
  document.addEventListener("pointermove", function (event) {
    if (!held || event.pointerId !== held.pointer) return;
    if (!event.buttons) {
      putDown(false); // let go where the page was not told, such as outside the window
      return;
    }
    held.x = event.clientX;
    held.y = event.clientY;
    if (!held.moving) {
      if (Math.abs(held.x - held.startX) + Math.abs(held.y - held.startY) < 6) return;
      pickUp();
    }
    follow();
  });
  document.addEventListener("pointerup", function (event) {
    if (held && event.pointerId === held.pointer) putDown(true);
  });
  document.addEventListener("pointercancel", function (event) {
    if (held && event.pointerId === held.pointer) putDown(false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && held && held.moving) putDown(false);
  });
})();
