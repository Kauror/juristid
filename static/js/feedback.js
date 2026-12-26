/* Tagasiside (docs/adr/0263, the owner's decisions of 18.12.2026).
 *
 * «Anna tagasisidet» in the bottom-left corner of every page switches the
 * pointing tool on. While it is on, the element under the cursor is outlined;
 * a click picks it (links and buttons do not fire), and selected text picks
 * the selection. A small panel takes the comment; «Salvesta» makes a picture
 * of the screen around the spot (the self-hosted html2canvas-pro, loaded only
 * then) and posts both. Esc or the button again switches the tool off.
 *
 * Every open comment on this address is a numbered marker at its spot, for
 * everybody who may see it; a click opens it. A comment whose element is no
 * longer on the page waits in a small tray above the button instead. An
 * address ending in `#tagasiside-<id>` (Haldus «Ava leht») opens that comment.
 */
(function () {
  "use strict";

  var root = null;
  var on = false;
  var hoverBox = null;
  var layer = null;
  var tray = null;
  var panel = null;
  var comments = [];
  var captureLoading = null;
  var hovered = null;

  function csrf() {
    var field = document.querySelector('input[name="csrfmiddlewaretoken"]');
    return field ? field.value : "";
  }

  function isOurs(node) {
    return !!(node && node.closest && node.closest("[data-fbk-ui]"));
  }

  function text(node, limit) {
    var value = ((node && (node.innerText || node.textContent)) || "").replace(/\s+/g, " ").trim();
    return limit ? value.slice(0, limit) : value;
  }

  function el(tag, cls, content) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content != null) node.textContent = content;
    return node;
  }

  // -- where a spot is ---------------------------------------------------------

  var STABLE_CLASS = /^[a-z][a-z0-9_-]*$/i;

  function classPart(node) {
    var names = [];
    for (var i = 0; i < node.classList.length && names.length < 3; i++) {
      var name = node.classList[i];
      if (STABLE_CLASS.test(name) && name.indexOf("fbk-") !== 0 && !/--(open|active|current|selected)$/.test(name)) {
        names.push(name);
      }
    }
    return names.length ? "." + names.map(cssEscape).join(".") : "";
  }

  function cssEscape(value) {
    return window.CSS && CSS.escape ? CSS.escape(value) : value.replace(/[^a-zA-Z0-9_-]/g, "\\$&");
  }

  /* A path from <main> (or <body>) down: tag plus up to three classes, with
   * :nth-of-type only where siblings would otherwise match too. An id is used
   * only when it is not generated (no digits), so the same spot on another
   * Teema gives the same path. */
  function selectorFor(node) {
    var parts = [];
    var current = node;
    while (current && current.nodeType === 1 && current !== document.body && parts.length < 12) {
      if (current.id && !/\d/.test(current.id) && document.querySelectorAll("#" + cssEscape(current.id)).length === 1) {
        parts.unshift("#" + cssEscape(current.id));
        break;
      }
      var part = current.tagName.toLowerCase() + classPart(current);
      var parent = current.parentElement;
      if (parent) {
        var same = 0;
        var index = 0;
        for (var i = 0; i < parent.children.length; i++) {
          var sibling = parent.children[i];
          if (sibling.tagName === current.tagName) {
            same += 1;
            if (sibling === current) index = same;
          }
        }
        if (same > 1) part += ":nth-of-type(" + index + ")";
      }
      parts.unshift(part);
      current = parent;
    }
    return parts.join(" > ");
  }

  function find(selector) {
    if (!selector) return null;
    try {
      return document.querySelector(selector);
    } catch (error) {
      return null;
    }
  }

  function headingAbove(node) {
    var heading = node.closest && node.closest("section, article, li, details, form, .panel");
    var probe = heading && heading.querySelector("h1, h2, h3, h4, summary, legend");
    if (!probe) {
      var all = document.querySelectorAll("main h1, main h2, main h3");
      for (var i = all.length - 1; i >= 0; i--) {
        if (all[i].compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) {
          probe = all[i];
          break;
        }
      }
    }
    return text(probe, 300);
  }

  /* The tab's title without the application's name: «Saadetud arvamus · Õigusloome». */
  function pageTitle() {
    var parts = document.title.split(" · ");
    if (parts.length > 1) parts.pop();
    return parts.join(" · ").trim().slice(0, 300);
  }

  function here() {
    return window.location.pathname + window.location.search;
  }

  // -- the pointing tool --------------------------------------------------------

  function setOn(value) {
    on = value;
    document.documentElement.classList.toggle("fbk-on", on);
    var button = root.querySelector("[data-fbk-toggle]");
    if (button) button.setAttribute("aria-pressed", on ? "true" : "false");
    if (!on) {
      hideHover();
      hovered = null;
    }
  }

  function showHover(node) {
    if (!hoverBox) {
      hoverBox = el("div", "fbk-hover");
      hoverBox.setAttribute("data-fbk-ui", "");
      document.body.appendChild(hoverBox);
    }
    var rect = node.getBoundingClientRect();
    hoverBox.style.left = rect.left + window.scrollX - 2 + "px";
    hoverBox.style.top = rect.top + window.scrollY - 2 + "px";
    hoverBox.style.width = rect.width + 4 + "px";
    hoverBox.style.height = rect.height + 4 + "px";
    hoverBox.hidden = false;
  }

  function hideHover() {
    if (hoverBox) hoverBox.hidden = true;
  }

  function onMove(event) {
    if (!on || panel) return;
    var node = event.target;
    if (!node || node.nodeType !== 1 || isOurs(node) || node === document.documentElement || node === document.body) {
      hideHover();
      return;
    }
    if (node !== hovered) {
      hovered = node;
      showHover(node);
    }
  }

  function swallow(event) {
    if (!on || isOurs(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
  }

  function onClick(event) {
    if (!on || isOurs(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
    if (panel) return;
    var selection = window.getSelection();
    if (selection && !selection.isCollapsed && text({ textContent: selection.toString() })) {
      pickSelection(selection);
      return;
    }
    var node = event.target;
    if (!node || node.nodeType !== 1) return;
    var rect = node.getBoundingClientRect();
    var spot = {
      element: node,
      offset_x: rect.width ? (event.clientX - rect.left) / rect.width : 0.5,
      offset_y: rect.height ? (event.clientY - rect.top) / rect.height : 0.5,
      selected_text: "",
      before: "",
      after: "",
    };
    openComposer(spot, event.pageX, event.pageY);
  }

  function pickSelection(selection) {
    var range = selection.getRangeAt(0);
    var node = range.commonAncestorContainer;
    if (node.nodeType !== 1) node = node.parentElement;
    if (!node || isOurs(node)) return;
    var whole = node.textContent || "";
    var chosen = selection.toString();
    var at = whole.indexOf(chosen);
    var rect = range.getBoundingClientRect();
    var box = node.getBoundingClientRect();
    var spot = {
      element: node,
      offset_x: box.width ? (rect.left - box.left) / box.width : 0,
      offset_y: box.height ? (rect.top - box.top) / box.height : 0,
      selected_text: chosen.slice(0, 2000),
      before: at > 0 ? whole.slice(Math.max(0, at - 60), at) : "",
      after: at >= 0 ? whole.slice(at + chosen.length, at + chosen.length + 60) : "",
      range: range.cloneRange(),
    };
    openComposer(spot, rect.left + window.scrollX, rect.bottom + window.scrollY);
  }

  function onMouseUp(event) {
    if (!on || panel || isOurs(event.target)) return;
    var selection = window.getSelection();
    if (selection && !selection.isCollapsed && selection.toString().trim()) {
      // The click that follows a drag is swallowed by onClick, which sees the
      // same selection; picking here would open the panel twice.
      event.stopPropagation();
    }
  }

  // -- panels ----------------------------------------------------------------------

  /* A comment somebody has begun to write. Only «Tühista», Esc and a finished
   * «Salvesta» end it: a click beside the box keeps it, with the cursor back in
   * the text where the click had nothing else to do. */
  function holdsComment() {
    var area = panel && panel.querySelector(".fbk-panel__text");
    return !!(area && area.value.trim());
  }

  function backToComment() {
    panel.querySelector(".fbk-panel__text").focus();
  }

  function closePanel() {
    if (panel && panel.parentNode) panel.parentNode.removeChild(panel);
    panel = null;
  }

  function place(node, x, y) {
    document.body.appendChild(node);
    var width = node.offsetWidth;
    var height = node.offsetHeight;
    var maxX = window.scrollX + document.documentElement.clientWidth - width - 16;
    var maxY = window.scrollY + window.innerHeight - height - 16;
    node.style.left = Math.max(window.scrollX + 16, Math.min(x + 12, maxX)) + "px";
    node.style.top = Math.max(window.scrollY + 16, Math.min(y + 12, maxY)) + "px";
  }

  function button(label, kind) {
    var node = el("button", "button " + (kind || "button--quiet") + " button--tiny", label);
    node.type = "button";
    return node;
  }

  function openComposer(spot, x, y) {
    closePanel();
    hideHover();
    showHover(spot.element);
    panel = el("div", "fbk-panel");
    panel.setAttribute("data-fbk-ui", "");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Anna tagasisidet");
    var quoted = spot.selected_text || text(spot.element, 200);
    if (quoted) panel.appendChild(el("blockquote", "fbk-panel__quote", quoted));
    var area = el("textarea", "fbk-panel__text");
    area.maxLength = 4000;
    area.setAttribute("aria-label", "Kommentaar");
    panel.appendChild(area);
    var error = el("p", "fbk-panel__error");
    error.hidden = true;
    panel.appendChild(error);
    var actions = el("div", "fbk-panel__actions");
    var cancel = button("Tühista");
    var save = button("Salvesta", "button--primary");
    actions.appendChild(cancel);
    actions.appendChild(save);
    panel.appendChild(actions);
    place(panel, x, y);
    area.focus();
    cancel.addEventListener("click", function () {
      closePanel();
      hideHover();
    });
    save.addEventListener("click", function () {
      var body = area.value.trim();
      if (!body) {
        area.focus();
        return;
      }
      save.disabled = true;
      cancel.disabled = true;
      send(spot, body).then(
        function (comment) {
          closePanel();
          setOn(false);
          comments.push(comment);
          drawMarkers();
        },
        function (message) {
          save.disabled = false;
          cancel.disabled = false;
          error.textContent = message || "Salvestamine ebaõnnestus.";
          error.hidden = false;
        }
      );
    });
  }

  function openComment(comment, x, y) {
    if (holdsComment()) {
      backToComment();
      return;
    }
    closePanel();
    panel = el("div", "fbk-panel");
    panel.setAttribute("data-fbk-ui", "");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", comment.code);
    panel.appendChild(
      el("p", "fbk-panel__meta", comment.code + " · " + comment.author + " · " + formatTime(comment.created_at))
    );
    if (comment.selected_text) panel.appendChild(el("blockquote", "fbk-panel__quote", comment.selected_text));
    panel.appendChild(el("p", "fbk-panel__body", comment.body));
    if (comment.screenshot_url) {
      var link = el("a");
      link.href = comment.screenshot_url;
      link.target = "_blank";
      link.rel = "noopener";
      var picture = el("img", "fbk-panel__shot");
      picture.src = comment.screenshot_url;
      picture.alt = comment.code + " ekraanipilt";
      picture.loading = "lazy";
      link.appendChild(picture);
      panel.appendChild(link);
    }
    var error = el("p", "fbk-panel__error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    panel.appendChild(error);
    function notDone() {
      error.textContent = "Salvestamine ebaõnnestus.";
      error.hidden = false;
    }
    var actions = el("div", "fbk-panel__actions");
    if (comment.may_change) {
      var remove = button("Kustuta");
      remove.addEventListener("click", function () {
        post(deleteUrl(comment), {}).then(function () {
          comments = comments.filter(function (c) {
            return c.id !== comment.id;
          });
          closePanel();
          drawMarkers();
        }).catch(notDone);
      });
      actions.appendChild(remove);
    }
    if (comment.may_set_status) {
      var fixed = button("Parandatud");
      fixed.addEventListener("click", function () {
        post(statusUrl(comment), { status: "FIXED" }).then(function () {
          comments = comments.filter(function (c) {
            return c.id !== comment.id;
          });
          closePanel();
          drawMarkers();
        }).catch(notDone);
      });
      actions.appendChild(fixed);
    }
    var close = button("Sulge");
    close.addEventListener("click", closePanel);
    actions.appendChild(close);
    panel.appendChild(actions);
    place(panel, x, y);
    close.focus();
    highlight(comment);
  }

  function formatTime(iso) {
    var when = new Date(iso);
    if (isNaN(when.getTime())) return "";
    return (
      when.getDate() + "." + (when.getMonth() + 1) + "." + when.getFullYear() + " " +
      String(when.getHours()).padStart(2, "0") + ":" + String(when.getMinutes()).padStart(2, "0")
    );
  }

  function base() {
    return root.getAttribute("data-fbk-create");
  }

  function statusUrl(comment) {
    return base() + comment.id + "/olek/";
  }

  function deleteUrl(comment) {
    return base() + comment.id + "/kustuta/";
  }

  function post(url, fields) {
    var body = new URLSearchParams();
    Object.keys(fields).forEach(function (key) {
      body.append(key, fields[key]);
    });
    return fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      redirect: "manual",
      headers: { "X-CSRFToken": csrf(), Accept: "application/json" },
    }).then(function (response) {
      if (!response.ok) throw new Error(String(response.status));
      return response.json();
    });
  }

  // -- the picture --------------------------------------------------------------

  function loadCapture() {
    if (window.html2canvas) return Promise.resolve(window.html2canvas);
    if (captureLoading) return captureLoading;
    captureLoading = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = root.getAttribute("data-fbk-capture");
      script.onload = function () {
        if (window.html2canvas) resolve(window.html2canvas);
        else reject(new Error("no html2canvas"));
      };
      script.onerror = reject;
      document.head.appendChild(script);
    });
    return captureLoading;
  }

  /* The library draws what is in the DOM, also what the browser does not show:
   * a closed <details>, a menu kept with `hidden`, a popover not open. Mark what
   * is not rendered here, and leave it out of the copy the library draws. */
  var HIDDEN_MARK = "data-fbk-unrendered";
  // Never boxes of their own, yet part of what is drawn.
  var KEEP = /^(OPTION|OPTGROUP|BR|WBR|COL|COLGROUP|SOURCE|TRACK|AREA|DEFS|STOP|CLIPPATH|LINEARGRADIENT|RADIALGRADIENT|MASK|PATTERN|SYMBOL|USE)$/i;

  function markUnrendered() {
    var marked = [];
    var all = document.body.getElementsByTagName("*");
    for (var i = 0; i < all.length; i++) {
      var node = all[i];
      if (isOurs(node) || node.hasAttribute(HIDDEN_MARK) || KEEP.test(node.tagName)) continue;
      var parent = node.parentElement;
      if (parent && parent.hasAttribute(HIDDEN_MARK)) continue;
      var style = window.getComputedStyle(node);
      if (style.display === "contents") continue;
      if (!shown(node, style)) {
        node.setAttribute(HIDDEN_MARK, "");
        marked.push(node);
      }
    }
    return marked;
  }

  function shown(node, style) {
    // A closed <details> keeps its content laid out but not painted (Chrome's
    // ::details-content); `checkVisibility` knows, and so does the parent's `open`.
    var parent = node.parentElement;
    if (parent && parent.tagName === "DETAILS" && !parent.open && node.tagName !== "SUMMARY") {
      return false;
    }
    if (node.checkVisibility && !node.checkVisibility({ visibilityProperty: true, opacityProperty: false })) {
      return false;
    }
    return node.getClientRects().length > 0 && style.visibility !== "hidden";
  }

  function dropUnrendered(copy) {
    var gone = copy.querySelectorAll("[" + HIDDEN_MARK + "]");
    for (var i = 0; i < gone.length; i++) {
      if (gone[i].parentNode) gone[i].parentNode.removeChild(gone[i]);
    }
  }

  /* The visible part of the page, with the spot outlined, at most 1400 px wide. */
  function screenshot(spot) {
    var width = document.documentElement.clientWidth;
    var height = window.innerHeight;
    var scale = Math.min(1, 1400 / Math.max(width, 1));
    document.documentElement.classList.add("fbk-capturing");
    var marked = [];
    return loadCapture()
      .then(function (capture) {
        marked = markUnrendered();
        return capture(document.body, {
          onclone: function (copy) {
            dropUnrendered(copy);
          },
          x: window.scrollX,
          y: window.scrollY,
          width: width,
          height: height,
          windowWidth: width,
          windowHeight: height,
          scale: scale,
          logging: false,
          useCORS: false,
          backgroundColor: window.getComputedStyle(document.body).backgroundColor || null,
          ignoreElements: function (node) {
            return isOurs(node) || node.matches("input[type=password]");
          },
        });
      })
      .then(function (canvas) {
        var rect = spot.range ? spot.range.getBoundingClientRect() : spot.element.getBoundingClientRect();
        var context = canvas.getContext("2d");
        // html2canvas leaves its own `scale` on the context; drawing in canvas pixels needs it gone
        // (otherwise the veil covers only the top-left part and the outline lands in the wrong place).
        context.setTransform(1, 0, 0, 1, 0, 0);
        var factor = canvas.width / width;
        var box = {
          x: (rect.left - 4) * factor,
          y: (rect.top - 4) * factor,
          w: (rect.width + 8) * factor,
          h: (rect.height + 8) * factor,
        };
        // Everything but the spot is dimmed, so the picture shows what was pointed at even small.
        context.save();
        context.fillStyle = "rgba(0, 0, 0, 0.35)";
        context.beginPath();
        context.rect(0, 0, canvas.width, canvas.height);
        context.rect(box.x, box.y, box.w, box.h);
        context.fill("evenodd");
        context.restore();
        spot.fractions = [
          Math.min(Math.max(rect.left / width, 0), 1),
          Math.min(Math.max(rect.top / height, 0), 1),
          Math.min(rect.width / width, 1),
          Math.min(rect.height / height, 1),
        ];
        context.lineWidth = Math.max(5, 5 * factor);
        context.strokeStyle =
          window.getComputedStyle(document.documentElement).getPropertyValue("--status-warning").trim() || "orange";
        context.strokeRect(box.x, box.y, box.w, box.h);
        var data = canvas.toDataURL("image/png");
        // Over the server's limit: keep the comment and leave the picture out.
        return data.length > 1900000 ? "" : data;
      })
      .catch(function () {
        return "";
      })
      .then(function (data) {
        marked.forEach(function (node) {
          node.removeAttribute(HIDDEN_MARK);
        });
        document.documentElement.classList.remove("fbk-capturing");
        return data;
      });
  }

  function send(spot, body) {
    return screenshot(spot).then(function (picture) {
      var payload = {
        path: here(),
        page_title: pageTitle(),
        selector: selectorFor(spot.element),
        element_text: text(spot.element, 200),
        context_heading: headingAbove(spot.element),
        selected_text: spot.selected_text,
        selection_before: spot.before,
        selection_after: spot.after,
        offset_x: spot.offset_x,
        offset_y: spot.offset_y,
        body: body,
        screenshot: picture,
        client: {
          viewport: window.innerWidth + "x" + window.innerHeight,
          screen: window.screen ? window.screen.width + "x" + window.screen.height : "",
          theme: document.documentElement.getAttribute("data-theme") || "",
          text_size: document.documentElement.getAttribute("data-text-size") || "",
          user_agent: navigator.userAgent,
          scroll: Math.round(window.scrollY) + "",
          spot: spot.fractions
            ? spot.fractions
                .map(function (n) {
                  return n.toFixed(4);
                })
                .join(",")
            : "",
        },
      };
      return fetch(base(), {
        method: "POST",
        body: JSON.stringify(payload),
        credentials: "same-origin",
        redirect: "manual",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf(), Accept: "application/json" },
      }).then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            if (!response.ok || !data.comment) throw (data && data.error) || "";
            return data.comment;
          });
      });
    });
  }

  // -- markers ----------------------------------------------------------------------

  function highlight(comment) {
    if (!window.CSS || !CSS.highlights || typeof window.Highlight === "undefined") return;
    CSS.highlights.delete("fbk-selected");
    if (!comment || !comment.selected_text) return;
    var node = find(comment.selector);
    if (!node) return;
    var walker = document.createTreeWalker(node, window.NodeFilter.SHOW_TEXT);
    var needle = comment.selected_text;
    var current;
    while ((current = walker.nextNode())) {
      var at = current.data.indexOf(needle);
      if (at >= 0) {
        var range = document.createRange();
        range.setStart(current, at);
        range.setEnd(current, at + needle.length);
        CSS.highlights.set("fbk-selected", new window.Highlight(range));
        return;
      }
    }
  }

  function markerFor(comment, index) {
    var marker = el("button", "fbk-marker", String(index + 1));
    marker.type = "button";
    if (String(comment.author_id || "") === root.getAttribute("data-fbk-me")) {
      marker.classList.add("fbk-marker--own");
    }
    marker.setAttribute("data-fbk-comment", comment.id);
    marker.setAttribute("aria-label", comment.code + ": " + comment.body.slice(0, 80));
    marker.title = comment.code + " · " + comment.author;
    marker.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      var box = marker.getBoundingClientRect();
      openComment(comment, box.right + window.scrollX, box.top + window.scrollY);
    });
    return marker;
  }

  function drawMarkers() {
    if (!layer) {
      layer = el("div", "fbk-layer");
      layer.setAttribute("data-fbk-ui", "");
      document.body.appendChild(layer);
      tray = el("div", "fbk-tray");
      tray.setAttribute("data-fbk-ui", "");
      document.body.appendChild(tray);
    }
    layer.textContent = "";
    tray.textContent = "";
    comments.forEach(function (comment, index) {
      var marker = markerFor(comment, index);
      var node = find(comment.selector);
      var rect = node && node.getBoundingClientRect();
      if (rect && (rect.width || rect.height) && node.getClientRects().length) {
        marker.style.left = rect.left + window.scrollX + rect.width * (comment.offset_x || 0) + "px";
        marker.style.top = rect.top + window.scrollY + rect.height * (comment.offset_y || 0) + "px";
        layer.appendChild(marker);
      } else {
        tray.appendChild(marker);
      }
    });
    tray.hidden = !tray.children.length;
  }

  var redrawTimer = null;
  function redrawSoon() {
    if (!comments.length) return;
    window.clearTimeout(redrawTimer);
    redrawTimer = window.setTimeout(drawMarkers, 120);
  }

  function load() {
    var url = root.getAttribute("data-fbk-list") + "?path=" + encodeURIComponent(here());
    return fetch(url, {
      credentials: "same-origin",
      // Never follow a redirect: a page that must not load twice (the
      // second-factor set-up makes a new key each time it loads) would.
      redirect: "manual",
      headers: { Accept: "application/json" },
    })
      .then(function (response) {
        return response.ok ? response.json() : { comments: [] };
      })
      .then(function (data) {
        comments = (data && data.comments) || [];
        comments.reverse();
        drawMarkers();
        openFromHash();
      })
      .catch(function () {
        /* No markers; the page itself is unaffected. */
      });
  }

  function openFromHash() {
    var match = window.location.hash.match(/^#tagasiside-([0-9a-f-]{36})$/);
    if (!match) return;
    var marker = document.querySelector('[data-fbk-comment="' + match[1] + '"]');
    if (!marker) return;
    marker.scrollIntoView({ block: "center" });
    window.setTimeout(function () {
      marker.click();
    }, 150);
  }

  function init() {
    root = document.querySelector("[data-fbk-root]");
    if (!root) return;
    root.querySelector("[data-fbk-toggle]").addEventListener("click", function (event) {
      event.preventDefault();
      if (holdsComment()) {
        backToComment();
        return;
      }
      closePanel();
      setOn(!on);
    });
    document.addEventListener("mousemove", onMove, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("mousedown", function (event) {
      if (on && !isOurs(event.target) && panel && !holdsComment()) closePanel();
    }, true);
    ["submit", "auxclick", "dblclick"].forEach(function (type) {
      document.addEventListener(type, swallow, true);
    });
    document.addEventListener("mouseup", onMouseUp, true);
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (panel) {
        closePanel();
        hideHover();
        if (window.CSS && CSS.highlights) CSS.highlights.delete("fbk-selected");
      } else if (on) {
        setOn(false);
      }
    });
    document.addEventListener("click", function (event) {
      if (!on && panel && !isOurs(event.target) && !holdsComment()) closePanel();
    });
    window.addEventListener("resize", redrawSoon);
    window.addEventListener("hashchange", openFromHash);
    document.addEventListener("htmx:afterSettle", redrawSoon);
    document.addEventListener("toggle", redrawSoon, true);
    if (window.ResizeObserver) new window.ResizeObserver(redrawSoon).observe(document.body);
    load();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
