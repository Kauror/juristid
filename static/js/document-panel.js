/* document-panel.js: one file's details and corrections in a drawer beside the list.
 *
 * Every way in is an ordinary link whose `data-docpanel` names the fragment
 * (`documents:document_panel`, app/documents/panel.py). Here a plain click
 * fetches it into the drawer (`[data-docpanel-drawer]`) and the page stays where
 * it was. With no script, in a new tab, or on a page without the drawer the link
 * goes to its own address: the list, drawn with the panel already open.
 *
 *  - The panel is fetched by htmx, so what is inside it is bound like any other
 *    swapped content, and a failed request says so the way every other one does
 *    (static/js/app.js). The drawer opens once there is something to show.
 *  - Focus moves into the drawer and Tab stays there; Escape, the ✕ and the
 *    backdrop close it, and focus goes back to the control it was opened from.
 *  - A panel the server drew open takes `paneel` out of the address, so a reload
 *    shows the list.
 */
(function () {
  "use strict";

  var PANEL_ID = "document-panel";
  var OPEN_EVENT = "juristid:menu-open";
  var PART = "paneel";

  /* `opener` is the control focus returns to; `request` drops a late answer. */
  var state = { opener: null, request: 0 };

  function drawer() {
    return document.querySelector("[data-docpanel-drawer]");
  }

  function isOpen() {
    var shell = drawer();
    return Boolean(shell) && !shell.hidden;
  }

  function focusQuietly(element) {
    if (element) {
      element.focus({ preventScroll: true });
    }
  }

  function focusables(panel) {
    return Array.prototype.filter.call(
      panel.querySelectorAll(
        'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary'
      ),
      function (element) {
        return element.offsetParent !== null;
      }
    );
  }

  /* The row's ⋯ menu closes when its command is chosen, so focus returns to ⋯. */
  function openerOf(link) {
    var shell = drawer();
    if (shell.contains(link)) {
      return state.opener;
    }
    var menu = link.closest("details[data-uxpopover]");
    if (!menu) {
      return link;
    }
    menu.open = false;
    return menu.querySelector("summary");
  }

  function show() {
    var shell = drawer();
    shell.hidden = false;
    shell.querySelector("[data-docpanel-panel]").scrollTop = 0;
    focusQuietly(shell.querySelector("#docpanel-heading"));
    document.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail: { id: PANEL_ID } }));
  }

  function open(link) {
    var content = drawer().querySelector("[data-docpanel-content]");
    var request = ++state.request;
    state.opener = openerOf(link);
    var stale = content.querySelector("[data-docpanel-body]");
    window.htmx
      .ajax("GET", link.getAttribute("data-docpanel"), { target: content, swap: "innerHTML" })
      .then(function () {
        var body = content.querySelector("[data-docpanel-body]");
        if (request === state.request && body && body !== stale) {
          show();
        }
      });
  }

  function forgetAddress() {
    var url = new URL(window.location.href);
    if (url.searchParams.has(PART)) {
      url.searchParams.delete(PART);
      window.history.replaceState(window.history.state, "", url);
    }
  }

  function close(restoreFocus) {
    var shell = drawer();
    if (!isOpen()) {
      return;
    }
    state.request += 1;
    shell.hidden = true;
    shell.querySelector("[data-docpanel-content]").textContent = "";
    var opener = state.opener;
    state.opener = null;
    if (restoreFocus && opener && document.contains(opener)) {
      focusQuietly(opener);
    }
  }

  document.addEventListener("click", function (event) {
    if (!event.target.closest || !drawer()) {
      return;
    }
    if (event.target.closest("[data-docpanel-dismiss]")) {
      event.preventDefault();
      close(true);
      return;
    }
    var link = event.target.closest("a[data-docpanel]");
    if (!link || !window.htmx || event.defaultPrevented) {
      return;
    }
    if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    open(link);
  });

  /* Escape before app.js sees it: there it folds the form's own `<details>`, and
     the one thing that opened here is the drawer. */
  document.addEventListener(
    "keydown",
    function (event) {
      if (isOpen() && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close(true);
      }
    },
    true
  );

  document.addEventListener("keydown", function (event) {
    if (!isOpen() || event.defaultPrevented || event.key !== "Tab") {
      return;
    }
    var panel = drawer().querySelector("[data-docpanel-panel]");
    var items = focusables(panel);
    var first = items[0];
    var last = items[items.length - 1];
    var active = document.activeElement;
    var inside = panel.contains(active);
    if (event.shiftKey && (!inside || active === first || active.id === "docpanel-heading")) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (!inside || active === last)) {
      event.preventDefault();
      first.focus();
    }
  });

  document.addEventListener(OPEN_EVENT, function (event) {
    if (!event.detail || event.detail.id !== PANEL_ID) {
      close(false);
    }
  });

  function arrive() {
    if (!isOpen()) {
      return;
    }
    /* Drawn open by the server: back to the row it is about when it closes. */
    var id = new URL(window.location.href).searchParams.get("dokument");
    var row = id ? document.getElementById("dokument-" + id) : null;
    state.opener = row ? row.querySelector("a[href]") : null;
    forgetAddress();
    focusQuietly(drawer().querySelector("#docpanel-heading"));
  }

  if (document.readyState === "complete") {
    arrive();
  } else {
    /* After the browser's own move to the #fragment. */
    window.addEventListener("load", arrive);
  }
})();
