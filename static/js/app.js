/*
 * Small behaviours only. Everything else is server-rendered HTML and HTMX.
 *
 * The rule this file follows: nothing here is the only way to do anything.
 * Every shortcut has a visible control, every disclosure is driven by a real
 * form control, and the page works with JavaScript disabled — the optional
 * composer fields simply start visible instead of hidden
 * (master specification 17.7).
 */
(function () {
  /* ---- A refused save must say why --------------------------------------
   * Every 400 this application returns from an HTMX endpoint carries the
   * re-rendered surface with the reason on it: the composer with its field
   * error and the text still in the box, the engagement form with what was
   * typed. htmx 2 does not swap 4xx by default, which means the server
   * explains itself and the page silently discards the explanation — somebody
   * presses Salvesta and nothing whatsoever happens.
   *
   * 409 for the same reason, and it is the one that costs most when dropped.
   * A stale whole-record save is refused with the surface re-rendered, the
   * person's own values still in it and the conflict named on it — and a
   * client that discards that answers a refusal with silence, which reads
   * exactly like a save that worked (`timeline_steps_view`, QA-004).
   *
   * Only 400, 409 and 422. A 404 is the authorization answer this application
   * gives for a record somebody may not touch, and swapping Django's error
   * page into a fragment target would be worse than ignoring it.
   *
   * `defer` on both scripts, htmx first, so the global is here.
   */
  if (window.htmx && window.htmx.config) {
    window.htmx.config.responseHandling = [
      { code: "204", swap: false },
      { code: "[23]..", swap: true },
      { code: "4(00|09|22)", swap: true, error: true },
      { code: "[45]..", swap: false, error: true },
    ];

    /* ---- Nothing a page showed is kept in the browser -------------------
     * htmx 2.0.x copies every page it pushes into history — the whole
     * <body>, register rows and restricted titles included — into
     * localStorage, where it outlives signing out, a restart and the next
     * person to use the profile (ENG-009). A signed-in page must not be
     * stored by anything (app/core/middleware.py), and the browser's own
     * storage is not an exception.
     *
     * So no snapshots at all, and Back/Forward loads the page again, as
     * whoever is signed in now, instead of resurrecting what an earlier
     * session was shown. A reload rather than htmx's own restore request:
     * a reload runs every binding on the page from the start, where a
     * restored copy came back carrying the `data-bound*` markers of the
     * page it was taken from and with its controls dead.
     */
    window.htmx.config.historyCacheSize = 0;
    window.htmx.config.refreshOnHistoryMiss = true;

    /* ---- htmx runs no code it did not ship with ------------------------
     * Every page is served with `script-src 'self'` (app/core/browser_policy.py,
     * ENG-124), and these three keep htmx inside that rather than tripping
     * over it:
     *
     * - `allowEval`: no `hx-on`, no `js:` values, no `[...]` trigger filter.
     *   Each of those is a string compiled into a function, which is exactly
     *   what the policy refuses. The one filter this application had — the
     *   `Sarnased teemad` chips — is decided below instead.
     * - `allowScriptTags`: a swapped fragment's `<script>` is never run. No
     *   fragment carries one; behaviour lives in this file and is bound on
     *   `htmx:afterSwap`.
     * - `includeIndicatorStyles`: htmx would otherwise add its own `<style>`
     *   to every page. Nothing here uses `.htmx-indicator` — the spinners and
     *   the dimming are styled from `.htmx-request` in static/css/app.css —
     *   so the injected rules only ever cost an inline style.
     */
    window.htmx.config.allowEval = false;
    window.htmx.config.allowScriptTags = false;
    window.htmx.config.includeIndicatorStyles = false;
  }

  /* ---- One address, one place in the history ---------------------------
   * `hx-push-url` pushes whatever address the answer came from, also when it
   * is the one already shown. The Teemad search answers while you type and
   * pushes `?q=…`; an Enter pressed after that asks for the same address, and
   * a second identical entry meant the first Back stayed where it was
   * (2026-10-23 bug-bounty, B-04). htmx 2.0.x reads `history.type` after this
   * event, so a push to the current address becomes a replace: the address
   * bar and the page agree and the history gains nothing.
   */
  document.addEventListener("htmx:beforeHistoryUpdate", function (event) {
    var update = event.detail && event.detail.history;
    if (!update || update.type !== "push" || !update.path) {
      return;
    }
    var target = new URL(update.path, window.location.href);
    var here = new URL(window.location.href);
    target.hash = "";
    here.hash = "";
    if (target.href === here.href) {
      update.type = "replace";
    }
  });

  /* And whatever an earlier version left behind. A zero cache size removes
   * the key only the next time htmx would have saved one, so it is removed
   * here, on every page — including the one signing out lands on. */
  try {
    window.localStorage.removeItem("htmx-history-cache");
  } catch (error) {
    /* Storage is blocked, so nothing was stored in it either. */
  }

  /* ---- One feature that fails to start does not take the others with it -
   * This whole file is one function, run once per page, and until 2026-10-18
   * an exception anywhere in it stopped everything registered after the
   * statement that threw — on every page, the request-failure notices and
   * the draft keeping below included (JARCH-004). Each feature that does work
   * while it starts — a load-time scan of the page, a binder run on
   * `DOMContentLoaded` or after a swap — now starts through `safeInit`, which
   * logs a failure to the console under the feature's name and lets the next
   * one start. It hides nothing from a developer: the error is still printed,
   * and the browser suite's console checks still see it. The same guard
   * separates two steps that run in one swap listener, so the first failing
   * does not skip the second.
   *
   * Registering a listener on `document` or `document.body` cannot throw, so
   * a feature that only does that needs no guard (docs/adr/0171).
   */
  function safeInit(name, init) {
    try {
      init();
    } catch (error) {
      if (window.console && window.console.error) {
        window.console.error("juristid: " + name + " failed", error);
      }
    }
  }

  /* ---- First: what a refused or failed request shows ---------------------
   * Registered before any feature starts, so nothing a feature does can stop
   * them being registered: the 400/409 swap and its empty-refusal guard, the
   * notice for a failure that is not a rendered refusal, the drafts carried
   * across a swap, and the files a refusal could not keep (docs/adr/0171).
   * htmx's own `responseHandling` above already swaps 400, 409 and 422; the
   * listeners here are what the page does with the answer.
   */

  /* ==== Workspace failures, and what a swap must not take with it =========
   *
   * Two defects with one cause: the Teema workspace is one column that most
   * saves replace whole, and until now the client only knew how to show the
   * refusals the server renders (ENG-012, ENG-034).
   *
   * **A failure that is not a rendered refusal was silent.** A 500, a proxy's
   * 502 during a restart, a dropped connection, an expired session and a stale
   * CSRF token all left `Salvesta` looking dead — and an expired gate was
   * worse: the browser followed the redirect and htmx swapped the password page
   * into the column, text and all. The server now answers the last two with a
   * marked 401 / 403 instead of a page (app/core/middleware.py
   * `HtmxSignInMiddleware`, app/core/views.py `csrf_failure`), and every
   * failure is shown here the same way: one sentence in Estonian, inside the
   * form that sent the request, saying that it was not saved and that the text
   * is still there. Nothing is swapped, so the text *is* still there. Nothing
   * is sent again on the person's behalf either: a POST that may or may not
   * have reached the database is the person's to repeat, and after a persona
   * change in another tab a quiet retry would save it under somebody else's
   * name.
   *
   * **A save in one panel threw away what was typed in the others.** The
   * column is replaced whole so the task, the process strip and the chronology
   * cannot disagree about the save that just happened (docs/adr/0074 §10), and
   * that stays. What changes is that each place a lawyer types into is marked
   * as a draft host (`data-draft-host`, with an id), and before a swap lands
   * every host that holds unsaved input, or text the server refused and drew
   * again as the field's own value — other than the one that sent the
   * request, whose answer is the server's to give — is carried across it with
   * htmx's own `hx-preserve`: the element itself moves, so its text, cursor,
   * chosen files and listeners move with it. Nothing is written to browser
   * storage; the draft only ever lives in the page it was typed into
   * (docs/adr/0107).
   *
   * A host is carried only into its own place. Where the new column has no
   * element with that id, or has one about a different record
   * (`data-draft-state` — the composer and `Muuda` beside a task that has
   * since been replaced), keeping the old form would post against something
   * the page no longer shows. That text is shown instead, read-only, as
   * `Salvestamata sisu` above the task, in the same shape the server uses for
   * the same situation (QA-06). A whole-record editor that is carried keeps
   * the revision it was opened with, so saving it later over a newer version
   * is refused as a conflict rather than overwriting it (docs/adr/0104).
   */

  /** What each autosaving box last had confirmed by the server. */
  var autosaved = new WeakMap();
  /** What each autosaving form has in flight. */
  var autosaving = new WeakMap();
  /** What each autosaving form sent on leaving, which no answer comes back for:
   *  the text, and whether a later save has named it (`carried`). */
  var autosaveFlushed = new WeakMap();

  var FAILURE_REASONS = {
    network: "Ühendus serveriga katkes.",
    server: "Serveris tekkis viga.",
    "sign-in": "Sisselogimine on aegunud.",
    csrf: "Leht on aegunud: sisselogimine muutus pärast lehe avamist, näiteks teises aknas.",
    forbidden: "Sellele toimingule puudub ligipääs.",
    missing: "Kirjet ei leitud või see pole sulle nähtav.",
    /* A request over the upload policy's limits (docs/adr/0182): answered 413
     * before any view ran, so nothing was saved. */
    "upload-too-large": "Valitud faile oli korraga liiga palju või need olid kokku liiga suured.",
    other: "",
  };

  /* A plain `fetch` follows the redirect to the sign-in page and gets that page
   * as a 200. None of the addresses fetched here redirects otherwise, so a
   * redirected answer is a signed-out one, never a fragment for this page. */
  function signedOut(response) {
    return response.redirected;
  }

  function failedAs(kind) {
    var error = new Error(kind);
    error.failure = kind;
    return error;
  }

  function failureKind(xhr) {
    var status = xhr ? xhr.status : 0;
    var marked = xhr ? xhr.getResponseHeader("X-Juristid-Failure") : null;
    if (!status) {
      return "network";
    }
    if (marked === "sign-in" || marked === "csrf" || marked === "upload-too-large") {
      return marked;
    }
    if (status === 403) {
      return "forbidden";
    }
    if (status === 404) {
      return "missing";
    }
    return status >= 500 ? "server" : "other";
  }

  function failureText(kind, writes) {
    var reason = FAILURE_REASONS[kind] || "";
    var tail = "";
    if (writes && (kind === "sign-in" || kind === "csrf")) {
      tail = "Sisestatud tekst on alles, kuid seda ei salvestatud — kopeeri see enne jätkamist.";
    } else if (kind === "upload-too-large") {
      tail = "Midagi ei salvestatud; vali vähem või väiksemaid faile.";
    } else if (writes && (kind === "missing" || kind === "forbidden")) {
      tail = "Sisestatud tekst on alles.";
    } else if (writes) {
      tail = "Sisestatud tekst on alles; proovi uuesti.";
    } else if (kind !== "sign-in" && kind !== "csrf") {
      tail = "Proovi uuesti.";
    }
    return [reason, tail].filter(Boolean).join(" ");
  }

  /* Where a failure is told: inside the form that sent the request, after its
   * controls, so it sits beside the thing that did not happen and covers
   * nothing. A control outside a form gets it right after itself. A piece the
   * page refreshes by itself (the bell's number, `data-background-swap`) has no
   * room beside it and nobody pressed it: that failure is told at the top of
   * the page's content instead. */
  function inBackground(elt) {
    return !!(elt && elt.closest && elt.closest("[data-background-swap]"));
  }

  function failureHost(elt) {
    if (!elt || !elt.closest || !document.contains(elt)) {
      return null;
    }
    return elt.closest("form") || elt;
  }

  /* `place`: a control in a long form whose failure belongs beside it, not
   * after the form's last field. The notice is then `place`'s next sibling. */
  function clearFailure(elt, place) {
    if (place) {
      var beside = place.nextElementSibling;
      if (beside && beside.hasAttribute("data-request-failure")) {
        beside.remove();
      }
      return;
    }
    if (inBackground(elt)) {
      var told = document.querySelector("[data-background-failure]");
      if (told) {
        told.remove();
      }
      return;
    }
    var host = failureHost(elt);
    if (!host) {
      return;
    }
    var old =
      host.tagName === "FORM"
        ? host.querySelector(":scope > [data-request-failure]")
        : host.nextElementSibling;
    if (old && old.hasAttribute("data-request-failure")) {
      old.remove();
    }
  }

  function showFailure(elt, kind, method, xhr, place) {
    var writes = String(method || "").toUpperCase() !== "GET";
    var notice = document.createElement("div");
    notice.className = "reqfail";
    notice.setAttribute("role", "alert");
    notice.setAttribute("data-request-failure", kind);
    var text = document.createElement("p");
    text.className = "reqfail__text";
    var lead = document.createElement("strong");
    lead.className = "reqfail__lead";
    lead.textContent = writes ? "Salvestamine ebaõnnestus." : "Sisu laadimine ebaõnnestus.";
    text.appendChild(lead);
    var rest = failureText(kind, writes);
    if (rest) {
      text.appendChild(document.createTextNode(" " + rest));
    }
    notice.appendChild(text);

    /* The one way forward for the two failures a retry cannot fix. A link and
     * a button the person chooses to use, never a navigation made for them:
     * leaving is what would lose the text. */
    var signIn = kind === "sign-in" && xhr ? xhr.getResponseHeader("X-Juristid-Sign-In") : "";
    if (signIn && signIn.charAt(0) === "/" && signIn.charAt(1) !== "/") {
      var link = document.createElement("a");
      link.className = "reqfail__action";
      link.href = signIn;
      link.textContent = "Logi uuesti sisse";
      notice.appendChild(link);
    } else if (kind === "csrf") {
      var reload = document.createElement("button");
      reload.type = "button";
      reload.className = "button button--quiet button--tiny reqfail__action";
      reload.textContent = "Laadi leht uuesti";
      reload.addEventListener("click", function () {
        window.location.reload();
      });
      notice.appendChild(reload);
    }

    clearFailure(elt, place);
    var background = !place && inBackground(elt);
    var host = background || place ? null : failureHost(elt);
    if (place) {
      place.insertAdjacentElement("afterend", notice);
      return;
    }
    if (background) {
      notice.setAttribute("data-background-failure", "");
    }
    if (host && host.tagName === "FORM") {
      host.appendChild(notice);
    } else if (host) {
      host.insertAdjacentElement("afterend", notice);
    } else {
      /* The control is gone — a swap replaced it while its request was out —
       * or it is one nobody pressed. The page still has to say it. */
      var main = document.getElementById("sisu") || document.body;
      main.insertBefore(notice, main.firstChild);
    }
    if (elt && elt.matches && elt.matches("form[data-autosave]")) {
      markAutosaveFailed(elt);
    }
  }

  function reportFailure(event, kind) {
    var detail = event.detail || {};
    var config = detail.requestConfig || {};
    var elt = detail.elt || config.elt || event.target;
    showFailure(elt, kind || failureKind(detail.xhr), config.verb, detail.xhr);
  }

  /* The autosave's own line says «Salvestatud HH:mm» after a save that worked.
   * After one that did not, it must not go on saying it. */
  function markAutosaveFailed(form) {
    var status = document.getElementById(form.getAttribute("data-autosave-status") || "");
    if (status) {
      status.textContent = "Salvestamata";
      status.classList.add("is-unsaved");
    }
  }

  function autosaveBox(form) {
    return form && form.querySelector ? form.querySelector("textarea") : null;
  }

  /* -- Unsaved input ------------------------------------------------------ */

  function selectChanged(select) {
    var options = select.options;
    if (select.multiple) {
      for (var i = 0; i < options.length; i += 1) {
        if (options[i].selected !== options[i].defaultSelected) {
          return true;
        }
      }
      return false;
    }
    /* A single select with no `selected` option shows its first one, and that
     * is not a change the person made. */
    var initial = 0;
    for (var j = 0; j < options.length; j += 1) {
      if (options[j].defaultSelected) {
        initial = j;
      }
    }
    return options.length > 0 && select.selectedIndex !== initial;
  }

  function controlChanged(control) {
    if (control.disabled) {
      return false;
    }
    var type = (control.type || "").toLowerCase();
    if (/^(hidden|submit|button|reset|image)$/.test(type)) {
      return false;
    }
    if (type === "file") {
      return !!(control.files && control.files.length);
    }
    if (type === "checkbox" || type === "radio") {
      return control.checked !== control.defaultChecked;
    }
    if (control.tagName === "SELECT") {
      return selectChanged(control);
    }
    return control.value !== control.defaultValue;
  }

  /* Which stored version an autosaving form's box was filled from: the hidden
   * `…-revision` the server renders and moves on with every 2xx
   * (templates/matters/partials/note_saved.html). Empty means never saved. */
  function autosaveRevision(form) {
    var field = form.querySelector('input[name$="-revision"]');
    return field ? field.value : "";
  }

  /* The texts this page has sent and had no answer to. Their save moves the
   * stored revision on without this page hearing of it, so the next save names
   * them (`…-sent`) and the server can tell this page's own words from another
   * tab's (app/matters/matter_edit_services.py `save_personal_note`). */
  function autosaveUnanswered(form) {
    var field = form.querySelector('input[name$="-revision"]');
    var texts = [];
    if (field && autosaving.has(form)) {
      texts.push(autosaving.get(form));
    }
    if (field && autosaveFlushed.has(form)) {
      texts.push(autosaveFlushed.get(form).text);
    }
    return { name: field ? field.name.replace(/-revision$/, "-sent") : "", texts: texts };
  }

  /* Whether the note has to be carried across a swap, judged against the
   * render that is about to replace it rather than against the last save this
   * page heard back about (JQA-003). A panel's answer can be rendered before
   * the note's autosave commits and still arrive after that autosave's 2xx:
   * the box then counts as saved, and the old render — the earlier text, the
   * earlier revision — used to replace it. The text vanished, and the next
   * keystroke autosaved against the earlier revision into a false 409.
   *
   * So the box is kept whenever it holds anything other than what the render
   * holds, and also when the render's revision is older than the box's: a
   * stale render never moves the token back. The revision is the row's
   * `updated_at` in UTC ISO form (app/matters/matter_edit_services.py
   * `personal_note_revision`), so string order is time order — even when
   * Python leaves out a zero microsecond, as `+` sorts before `.`. A render
   * that is newer and holds the same text is let through. A render with other
   * text is never adopted over the box: if another tab saved it, the next
   * autosave is the existing 409 with the newer text beside the box
   * (docs/adr/0077, docs/adr/0107 §2). */
  function autosaveOutdatedBy(host, place) {
    var box = autosaveBox(host);
    var incoming = place ? autosaveBox(place) : null;
    if (!box) {
      return false;
    }
    if (!incoming) {
      return autosaved.has(box) && box.value !== autosaved.get(box);
    }
    return box.value !== incoming.value || autosaveRevision(place) < autosaveRevision(host);
  }

  function holdsUnsavedInput(host) {
    if (host.hasAttribute("data-autosave")) {
      /* Whether it is kept is decided against the answer, in `keepDrafts`. */
      return !!autosaveBox(host);
    }
    var controls = host.querySelectorAll("input, textarea, select");
    for (var i = 0; i < controls.length; i += 1) {
      if (controlChanged(controls[i])) {
        return true;
      }
    }
    return false;
  }

  function controlLabel(control) {
    var label = null;
    if (control.id && window.CSS && CSS.escape) {
      label = document.querySelector('label[for="' + CSS.escape(control.id) + '"]');
    }
    label = label || control.closest("label");
    var text = label ? label.textContent : control.getAttribute("aria-label") || "";
    return text.replace(/\s+/g, " ").trim() || "Tekst";
  }

  /* What a host held that the page is about to stop showing: label and value,
   * as text, for a person to read and copy. A chosen file cannot be carried
   * as text; its name is, so the person knows to choose it again. */
  function unsavedLines(host) {
    var lines = [];
    host.querySelectorAll("input, textarea, select").forEach(function (control) {
      if (!controlChanged(control) && !(control.closest("[data-draft-refused]") && isTypedText(control))) {
        return;
      }
      var type = (control.type || "").toLowerCase();
      var value = "";
      if (type === "file") {
        value = Array.prototype.map
          .call(control.files, function (file) {
            return file.name;
          })
          .join(", ");
        value += " — fail tuleb uuesti valida";
      } else if (type === "checkbox" || type === "radio") {
        return;
      } else if (control.tagName === "SELECT") {
        value = Array.prototype.filter
          .call(control.options, function (option) {
            return option.selected;
          })
          .map(function (option) {
            return option.textContent.trim();
          })
          .join(", ");
      } else {
        value = control.value;
      }
      if (value.trim()) {
        lines.push([controlLabel(control), value]);
      }
    });
    return lines;
  }

  var unsavedCount = 0;

  function showUnsaved(region, lines) {
    if (!region || !lines.length) {
      return;
    }
    unsavedCount += 1;
    var heading = "salvestamata-kliendis-" + unsavedCount;
    var section = document.createElement("section");
    section.className = "unsaved";
    section.setAttribute("role", "status");
    section.setAttribute("aria-labelledby", heading);
    var h2 = document.createElement("h2");
    h2.className = "rowlabel";
    h2.id = heading;
    h2.textContent = "Salvestamata sisu";
    var note = document.createElement("p");
    note.className = "unsaved__note";
    note.textContent =
      "Seda ei salvestatud: kirje, mille juures see oli, muutus vahepeal. " +
      "Kopeeri see endale enne, kui lehe uuesti laadid.";
    var list = document.createElement("dl");
    list.className = "unsaved__body";
    lines.forEach(function (line) {
      var dt = document.createElement("dt");
      dt.className = "unsaved__label";
      dt.textContent = line[0];
      var dd = document.createElement("dd");
      dd.className = "unsaved__value";
      dd.textContent = line[1];
      list.appendChild(dt);
      list.appendChild(dd);
    });
    section.appendChild(h2);
    section.appendChild(note);
    section.appendChild(list);
    var task = region.querySelector("#praegune-tegevus");
    if (task && task.parentNode) {
      task.parentNode.insertBefore(section, task);
    } else {
      region.insertBefore(section, region.firstChild);
    }
  }

  /* Which `LISA TEEMALE` choices were showing this host. The panels open off
   * radios the server sets from what *it* is answering, so a panel carried
   * across a save somebody made elsewhere would arrive hidden. Only a chain
   * that was entirely open is recorded: a draft left in a panel the person had
   * already switched away from stays where they left it. */
  function openChoices(host) {
    var picks = [];
    for (var panel = host; panel; panel = panel.parentElement) {
      if (panel.hasAttribute("data-addpanel") && panel.id) {
        var pick = document.getElementById(panel.id + "-valik");
        /* A radio for a `LISA TEEMALE` choice, a checkbox for `✓ Tehtud`
           (docs/adr/0140 §1): either way the input is what holds "open". */
        if (pick && (pick.type === "radio" || pick.type === "checkbox")) {
          if (!pick.checked) {
            return [];
          }
          picks.push(pick.id);
        }
      }
    }
    return picks;
  }

  function swapReplaces(detail) {
    var elt = detail.requestConfig && detail.requestConfig.elt;
    var style = detail.swapOverride;
    if (!style && elt && elt.closest) {
      var owner = elt.closest("[hx-swap]");
      style = owner ? owner.getAttribute("hx-swap") : "";
    }
    style = (style || (window.htmx && window.htmx.config.defaultSwapStyle) || "innerHTML").split(" ")[0];
    return style === "outerHTML" || style === "innerHTML";
  }

  var carried = null;

  function keepDrafts(detail) {
    carried = null;
    var target = detail.target;
    var requester = detail.requestConfig && detail.requestConfig.elt;
    if (!target || !target.querySelectorAll || !swapReplaces(detail)) {
      return;
    }
    var hosts = Array.prototype.filter.call(
      target.querySelectorAll("[data-draft-host][id]"),
      function (host) {
        return (
          host !== target &&
          !(requester && host.contains(requester)) &&
          (holdsUnsavedInput(host) || holdsRefusedText(host))
        );
      },
    );
    if (!hosts.length) {
      return;
    }
    var response = String(detail.serverResponse || "");
    if (/<(html|head|body)[\s>]/i.test(response)) {
      /* A whole document is htmx's to parse, title and all; a fragment
       * template would drop the parts it treats specially. No workspace
       * answer is one. */
      return;
    }
    var template = document.createElement("template");
    template.innerHTML = response;
    var fresh = template.content;
    var kept = [];
    var lost = [];
    hosts.forEach(function (host) {
      var place = fresh.getElementById(host.id);
      if (host.hasAttribute("data-autosave") && !autosaveOutdatedBy(host, place)) {
        return;
      }
      var same =
        place &&
        place.hasAttribute("data-draft-host") &&
        (place.getAttribute("data-draft-state") || "") === (host.getAttribute("data-draft-state") || "");
      if (same) {
        place.setAttribute("hx-preserve", "true");
        kept.push({ id: host.id, picks: openChoices(host) });
      } else {
        lost = lost.concat(unsavedLines(host));
      }
    });
    if (kept.length) {
      detail.serverResponse = template.innerHTML;
    }
    carried = { xhr: detail.xhr, targetId: target.id, kept: kept, lost: lost };
  }

  function settleDrafts(detail) {
    if (!carried || carried.xhr !== detail.xhr) {
      return;
    }
    var done = carried;
    carried = null;
    done.kept.forEach(function (entry) {
      var host = document.getElementById(entry.id);
      if (host) {
        /* The element htmx put back is the old one, which never had the
         * marker; this only makes sure no copy of it lingers to carry the
         * host again on a later swap where it holds nothing. */
        host.removeAttribute("hx-preserve");
      }
      entry.picks.forEach(function (id) {
        var pick = document.getElementById(id);
        if (pick) {
          pick.checked = true;
        }
      });
    });
    showUnsaved(document.getElementById(done.targetId), done.lost);
  }

  /* -- Files a refusal could not keep (JUX-001) ----------------------------
   * A refused save answers 400 with the surface re-rendered, and the text that
   * was typed comes back from the server. The chosen files cannot: no browser
   * lets a page put a file into a file input, so the drop box used to reset
   * without a word, and the corrected save stored the record with no files
   * (docs/adr/0107, amendment of 2026-10-18).
   *
   * So the names are taken from the form as its request leaves, and when the
   * answer is a refusal the re-rendered form says, beside its drop box, which
   * files have to be chosen again. Until they are, a save pressed in that form
   * is stopped in the page, the same notice takes focus, and the person either
   * chooses the files again or says `Salvesta ilma failita`. Nothing is kept
   * in the browser beyond the names, and a page with no script is unchanged:
   * the files are optional and the server takes a record without them. */
  var filesInFlight = new WeakMap();
  var filesAgainCount = 0;

  function chosenFileNames(form) {
    var names = [];
    form.querySelectorAll("input[type=file]").forEach(function (field) {
      if (field.disabled || !field.files) {
        return;
      }
      Array.prototype.forEach.call(field.files, function (file) {
        names.push(file.name);
      });
    });
    return names;
  }

  /* Where the refused form is found again once the answer has replaced it:
   * the panel or draft host around it, by id, and inside that the form that
   * posts to the same address. A form outside any host is found by its
   * address alone, and only when exactly one form on the page has it. */
  function formPlace(form) {
    var host = form.closest("[data-draft-host][id], [data-addpanel][id]");
    return {
      hostId: host ? host.id : "",
      formId: form.id || "",
      post: form.getAttribute("hx-post") || "",
    };
  }

  function formAt(place) {
    if (place.formId) {
      var byId = document.getElementById(place.formId);
      if (byId && byId.tagName === "FORM") {
        return byId;
      }
    }
    var scope = place.hostId ? document.getElementById(place.hostId) : document;
    if (!scope || !place.post) {
      return null;
    }
    var forms = Array.prototype.filter.call(scope.querySelectorAll("form"), function (form) {
      return form.getAttribute("hx-post") === place.post && !!form.querySelector("input[type=file]");
    });
    return forms.length === 1 ? forms[0] : null;
  }

  function filesAgainNotice(form) {
    return form ? form.querySelector("[data-files-again]") : null;
  }

  function filesAgainText(names) {
    var lead = names.length === 1 ? "Fail tuleb uuesti valida: " : "Failid tuleb uuesti valida: ";
    return lead + names.join(", ");
  }

  function showFilesAgain(form, names) {
    if (!form || !names.length) {
      return;
    }
    var old = filesAgainNotice(form);
    if (old) {
      old.remove();
    }
    filesAgainCount += 1;
    var notice = document.createElement("div");
    notice.className = "filesagain";
    notice.id = "fail-uuesti-" + filesAgainCount;
    notice.setAttribute("role", "status");
    notice.setAttribute("aria-live", "polite");
    notice.setAttribute("tabindex", "-1");
    notice.setAttribute("data-files-again", "");
    notice.filesAgainNames = names.slice();
    var drop = form.querySelector("[data-filedrop], [data-upload-zone]");
    if (drop && drop.parentNode) {
      drop.parentNode.insertBefore(notice, drop.nextSibling);
    } else {
      var actions = form.querySelector(".addform__actions");
      form.insertBefore(notice, actions && actions.parentNode === form ? actions : null);
    }
    /* Filled after it is in the page: a live region that arrives already
     * holding its words is not reliably read out. */
    window.setTimeout(function () {
      if (!notice.firstChild) {
        fillFilesAgain(notice, false);
      }
    }, 50);
  }

  function fillFilesAgain(notice, asking) {
    var names = notice.filesAgainNames || [];
    notice.textContent = "";
    var text = document.createElement("p");
    text.className = "filesagain__text";
    var lead = document.createElement("strong");
    lead.className = "filesagain__lead";
    lead.textContent = filesAgainText(names) + ".";
    text.appendChild(lead);
    text.appendChild(
      document.createTextNode(
        " Salvestamine ei õnnestunud ja brauser ei hoia " +
          (names.length === 1 ? "valitud faili" : "valitud faile") +
          " alles.",
      ),
    );
    notice.appendChild(text);
    if (!asking) {
      return;
    }
    var ask = document.createElement("p");
    ask.className = "filesagain__text";
    ask.textContent =
      names.length === 1
        ? "Fail on valimata. Vali see uuesti või salvesta ilma failita."
        : "Failid on valimata. Vali need uuesti või salvesta ilma failideta.";
    notice.appendChild(ask);
    var actions = document.createElement("div");
    actions.className = "filesagain__actions";
    var pick = document.createElement("button");
    pick.type = "button";
    pick.className = "button button--quiet button--tiny";
    pick.setAttribute("data-files-again-pick", "");
    pick.textContent = names.length === 1 ? "Vali fail uuesti" : "Vali failid uuesti";
    var skip = document.createElement("button");
    skip.type = "button";
    skip.className = "button button--quiet button--tiny";
    skip.setAttribute("data-files-again-skip", "");
    skip.textContent = "Salvesta ilma failita";
    actions.appendChild(pick);
    actions.appendChild(skip);
    notice.appendChild(actions);
  }

  /* A save pressed while the notice stands and nothing has been chosen. */
  function stopsForFiles(form) {
    var notice = filesAgainNotice(form);
    if (!notice || chosenFileNames(form).length) {
      return false;
    }
    fillFilesAgain(notice, true);
    notice.focus();
    return true;
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    var button =
      target && target.closest ? target.closest("[data-files-again-pick], [data-files-again-skip]") : null;
    var form = button ? button.closest("form") : null;
    if (!form) {
      return;
    }
    var notice = filesAgainNotice(form);
    if (button.hasAttribute("data-files-again-pick")) {
      var field = form.querySelector("input[type=file]:not([disabled])");
      if (field) {
        field.click();
      }
      return;
    }
    if (notice) {
      notice.remove();
    }
    if (typeof form.requestSubmit === "function") {
      form.requestSubmit();
    } else if (window.htmx) {
      window.htmx.trigger(form, "submit");
    }
  });

  /* Choosing files again — picked or dropped, both end in `change` — is the
   * answer the notice asked for. */
  document.addEventListener("change", function (event) {
    var field = event.target;
    if (!field || field.type !== "file" || !field.files || !field.files.length || !field.form) {
      return;
    }
    var notice = filesAgainNotice(field.form);
    if (notice) {
      notice.remove();
    }
  });

  function noteFilesLeaving(detail) {
    var form = detail.elt;
    if (!form || form.tagName !== "FORM" || !detail.xhr) {
      return;
    }
    var names = chosenFileNames(form);
    if (names.length) {
      filesInFlight.set(detail.xhr, { place: formPlace(form), names: names });
    }
  }

  function tellFilesAgain(detail) {
    var xhr = detail.xhr;
    var sent = xhr ? filesInFlight.get(xhr) : null;
    if (!sent) {
      return;
    }
    filesInFlight.delete(xhr);
    if (xhr.status === 400 || xhr.status === 409 || xhr.status === 422) {
      showFilesAgain(formAt(sent.place), sent.names);
    }
  }

  /* -- The listeners, each registered once for the life of the page ------- */

  /* A rejected save returns 400 with the surface re-rendered and the errors in
   * place, and a refused autosave returns 409 with the conflict beside the
   * box. HTMX drops non-2xx responses unless told otherwise, which would make
   * a validation failure look like nothing happened at all — and would make a
   * personal note that was *not* saved look exactly like one that was
   * (app/matters/matter_edit_views.py `_note_conflict`, QA-09).
   *
   * **An empty refusal is not swapped.** There is nothing in it to show, and
   * swapping nothing into the target deletes the target: the note's refused
   * save (a bare 400) used to remove its own status line, and every later
   * autosave then had nowhere to land. It is reported as a failure instead. */
  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    var status = detail.xhr && detail.xhr.status;
    if (status === 400 || status === 409) {
      detail.shouldSwap = true;
      detail.isError = false;
    }
    if (status >= 400 && status < 500 && !String(detail.serverResponse || "").trim()) {
      detail.shouldSwap = false;
      detail.isError = true;
    }
    if (detail.shouldSwap) {
      keepDrafts(detail);
    }
  });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    safeInit("settleDrafts", function () {
      settleDrafts(event.detail || {});
    });
    safeInit("tellFilesAgain", function () {
      tellFilesAgain(event.detail || {});
    });
  });

  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var elt = event.detail && event.detail.elt;
    if (elt && elt.tagName === "FORM" && stopsForFiles(elt)) {
      /* Cancelled before htmx marks anything in flight: nothing is posted,
       * and the save-once token stays unspent for the real save. */
      event.preventDefault();
      return;
    }
    noteFilesLeaving(event.detail || {});
    clearFailure(elt);
    if (elt && elt.matches && elt.matches("form[data-autosave]")) {
      var box = autosaveBox(elt);
      if (box) {
        autosaving.set(elt, box.value);
      }
    }
  });

  document.body.addEventListener("htmx:configRequest", function (event) {
    var detail = event.detail || {};
    var elt = detail.elt;
    if (!elt || !elt.matches || !elt.matches("form[data-autosave]")) {
      return;
    }
    var unanswered = autosaveUnanswered(elt);
    if (unanswered.texts.length) {
      detail.parameters[unanswered.name] = unanswered.texts;
    }
    if (autosaveFlushed.has(elt)) {
      autosaveFlushed.get(elt).carried = true;
    }
  });

  /* Only a 2xx moves what the note last saved. htmx fires `afterRequest` on
   * errors, aborts and timeouts as well, and moving it there disarmed the
   * unload flush below for exactly the text that had failed to save. A 409 is
   * the conflict, and the box keeps saying so until it is reconciled. */
  document.body.addEventListener("htmx:afterRequest", function (event) {
    var detail = event.detail || {};
    var elt = detail.elt;
    if (!elt || !elt.matches || !elt.matches("form[data-autosave]")) {
      return;
    }
    var box = autosaveBox(elt);
    var status = detail.xhr ? detail.xhr.status : 0;
    if (box && autosaving.has(elt) && status >= 200 && status < 300) {
      autosaved.set(box, autosaving.get(elt));
      if (autosaveFlushed.has(elt) && autosaveFlushed.get(elt).carried) {
        autosaveFlushed.delete(elt);
      }
    }
    autosaving.delete(elt);
  });

  /* The inline refusals (400/409/422 with a body) are the server's own answer
   * and are already on the page; everything else that is an error is told. */
  document.body.addEventListener("htmx:responseError", function (event) {
    var detail = event.detail || {};
    var xhr = detail.xhr;
    var status = xhr ? xhr.status : 0;
    if ((status === 400 || status === 409 || status === 422) && String(xhr.response || "").trim()) {
      return;
    }
    reportFailure(event);
  });
  document.body.addEventListener("htmx:sendError", function (event) {
    reportFailure(event, "network");
  });
  document.body.addEventListener("htmx:timeout", function (event) {
    reportFailure(event, "network");
  });

  /* The one case the debounce cannot cover: a line typed into the note and the
   * tab closed inside the delay, or a note whose last save failed. One
   * listener for the page, asking whichever note is there now — it used to be
   * one more listener per swap, each holding a box that no longer existed. */
  window.addEventListener("beforeunload", function (event) {
    document.querySelectorAll("form[data-autosave]").forEach(function (form) {
      var box = autosaveBox(form);
      if (!box || !autosaved.has(box)) {
        return;
      }
      /* An autosave still travelling will store its own text, so the box is
       * sent even when it is back to what was last confirmed. */
      if (box.value === autosaved.get(box) && !autosaving.has(form)) {
        return;
      }
      var url = form.getAttribute("hx-post");
      if (url && navigator.sendBeacon) {
        var data = new FormData(form);
        var unanswered = autosaveUnanswered(form);
        unanswered.texts.forEach(function (text) {
          data.append(unanswered.name, text);
        });
        if (navigator.sendBeacon(url, data)) {
          autosaveFlushed.set(form, { text: box.value, carried: false });
        }
      }
    });
    /* And the drafts nothing saves by itself (below). */
    askBeforeLeaving(event);
  });

  /* ---- Leaving with text that was never saved --------------------------
   * A swap carries every draft host across (above), but nothing carried one
   * across *leaving the page*: text typed into the composer, a `LISA TEEMALE`
   * panel or a row's `Muuda`, and then a click on `Teemad`, a tab or any other
   * link, was gone without a word — and nothing is kept in browser storage to
   * bring it back (docs/adr/0107 §2). So the page asks the browser's own
   * «leave this page?» question, and only then:
   *
   *   - a draft host (`data-draft-host`) holds input that differs from what the
   *     server rendered into it — the same test the swap uses, so a clean page
   *     never asks;
   *   - or a draft host the server answered with a **refusal** still holds
   *     typed text. A refused save re-renders the form with the text in its
   *     `value`, so the swap's test sees nothing changed — but none of it was
   *     saved. The host is marked `data-draft-refused` when a 4xx answer
   *     settles, and the mark goes with the first 2xx answer to the same host
   *     (or with the host itself, when a save replaces it);
   *   - not the note, which saves itself and flushes on leaving (above);
   *   - not the hosts of a form being submitted the ordinary way, which is the
   *     person sending that text rather than leaving it — every other host
   *     still counts;
   *   - not the one unload a same-tab click on a file download starts
   *     (`…/tõend/<id>/`, `data-download`): the browser asks before it knows
   *     the answer is a file, and the page stays where it is. The excuse is
   *     used up by that unload, so the next link still asks;
   *   - not the host whose own save answered by reloading or redirecting the
   *     page (`HX-Refresh`, `HX-Redirect`): that text is what was just saved.
   *
   * A successful save replaces its host with an empty one, so it stops
   * counting by itself; Back, a tab switch or a link on a page with nothing
   * typed are untouched. The browser decides the wording; nothing is stored.
   *
   * **For browser tests:** Playwright accepts a `beforeunload` dialog when no
   * `dialog` listener is registered. A test that registers one for another
   * reason, and then leaves a page with typed text, must answer it
   * (`page.on("dialog", lambda d: d.accept())`, `e2e/conftest.py`
   * `accept_leave_prompts`). */
  var submittedNatively = { at: 0, form: null };
  var downloadClickedAt = 0;
  var leavingAfterSave = null;
  var requestHosts = new WeakMap();

  /* htmx cancels the submits it sends itself on the form, before this
     listener on the document hears them, so only a real navigation is left.
     Remembered for a moment only: a submit that answers with a download
     leaves the page where it is, and the guard must still stand after it. */
  document.addEventListener("submit", function (event) {
    if (!event.defaultPrevented) {
      submittedNatively = { at: Date.now(), form: event.target };
    }
  });

  /* A same-tab link to a file's bytes (`…/tõend/<id>/`, or one marked
     `data-download`). A link with `download`, or one opening another tab,
     never unloads this page, so it needs no exemption. */
  function isDownloadLink(link) {
    if (link.hasAttribute("download") || (link.target && link.target !== "_self")) {
      return false;
    }
    if (link.hasAttribute("data-download")) {
      return true;
    }
    var path = "";
    try {
      path = decodeURIComponent(new URL(link.href, window.location.href).pathname);
    } catch (error) {
      return false;
    }
    return /\/tõend\/[0-9a-f-]{36}\/$/i.test(path);
  }

  /* Bubbling, so a click another listener cancelled is seen as cancelled; a
     modified click opens elsewhere and leaves this page alone. */
  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || event.button !== 0) {
      return;
    }
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    var link = event.target && event.target.closest ? event.target.closest("a[href]") : null;
    if (link && isDownloadLink(link)) {
      downloadClickedAt = Date.now();
    }
  });

  window.addEventListener("pageshow", function () {
    submittedNatively = { at: 0, form: null };
    downloadClickedAt = 0;
    leavingAfterSave = null;
  });

  document.body.addEventListener("htmx:beforeOnLoad", function (event) {
    var xhr = event.detail && event.detail.xhr;
    if (!xhr) {
      return;
    }
    if (xhr.getResponseHeader("HX-Refresh") === "true" || xhr.getResponseHeader("HX-Redirect")) {
      var elt = event.detail.elt;
      leavingAfterSave = elt && elt.closest ? elt.closest("[data-draft-host][id]") || elt : null;
    }
  });

  /* The choices a person made in a host — a select, a radio, a checkbox set
     differently from how the server drew it — as name, value and state. A
     refusal re-renders them as the new defaults, so they are written down as
     the request leaves and read again against the re-rendered host. */
  function changedChoices(host) {
    var made = [];
    host.querySelectorAll('select, input[type="radio"], input[type="checkbox"]').forEach(function (control) {
      if (control.disabled || !controlChanged(control)) {
        return;
      }
      if (control.tagName === "SELECT") {
        made.push({ name: control.name, select: control.value });
      } else {
        made.push({ name: control.name, value: control.value, checked: control.checked });
      }
    });
    return made;
  }

  /* Which draft host sent each request, by id: the answer replaces the
     element, so the host is found again by its id once the answer is in. */
  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var detail = event.detail || {};
    var elt = detail.elt;
    var host = elt && elt.closest ? elt.closest("[data-draft-host][id]") : null;
    if (host && detail.xhr) {
      requestHosts.set(detail.xhr, {
        id: host.id,
        choices: changedChoices(host).concat(host.refusedChoices || []),
      });
    }
  });

  document.body.addEventListener("htmx:afterSettle", function (event) {
    var xhr = event.detail && event.detail.xhr;
    var sent = xhr ? requestHosts.get(xhr) : null;
    var host = sent ? document.getElementById(sent.id) : null;
    if (!host) {
      return;
    }
    if (xhr.status >= 400) {
      host.setAttribute("data-draft-refused", "");
      host.refusedChoices = sent.choices;
    } else {
      host.removeAttribute("data-draft-refused");
      host.refusedChoices = null;
    }
  });

  function stillChosen(place, choice) {
    return Array.prototype.some.call(place.querySelectorAll("select, input"), function (control) {
      if (control.disabled || control.name !== choice.name) {
        return false;
      }
      if (Object.prototype.hasOwnProperty.call(choice, "select")) {
        return control.tagName === "SELECT" && control.value === choice.select;
      }
      return control.value === choice.value && control.checked === choice.checked;
    });
  }

  var TYPED_CONTROLS =
    "textarea, input:not([type]), " +
    'input[type="text"], input[type="search"], input[type="number"], input[type="tel"], ' +
    'input[type="url"], input[type="email"], input[type="file"]';

  function isTypedText(control) {
    if (!control.matches(TYPED_CONTROLS) || control.disabled || control.readOnly) {
      return false;
    }
    if (control.type === "file") {
      return !!(control.files && control.files.length);
    }
    if (control.hasAttribute("data-datepicker") || control.classList.contains("dateinput")) {
      return false;
    }
    return control.value.trim() !== "";
  }

  /* What a refused host still holds of the person's own: words in a box (not
     a date the form fills in by itself, a hidden token or a read-only line),
     a chosen file, or a choice they made before the save that is still made. */
  function holdsRefusedText(host) {
    var refused = host.hasAttribute("data-draft-refused")
      ? [host]
      : Array.prototype.slice.call(host.querySelectorAll("[data-draft-refused]"));
    return refused.some(function (place) {
      var typed = Array.prototype.some.call(place.querySelectorAll("textarea, input"), isTypedText);
      return (
        typed ||
        (place.refusedChoices || []).some(function (choice) {
          return stillChosen(place, choice);
        })
      );
    });
  }

  function holdsTextNobodySaved() {
    var recent = Date.now() - submittedNatively.at < 2000 ? submittedNatively.form : null;
    var hosts = document.querySelectorAll("[data-draft-host][id]");
    for (var i = 0; i < hosts.length; i += 1) {
      var host = hosts[i];
      if (host.hasAttribute("data-autosave")) {
        continue;
      }
      if (leavingAfterSave && (host === leavingAfterSave || host.contains(leavingAfterSave))) {
        continue;
      }
      if (recent && (host.contains(recent) || recent.contains(host))) {
        continue;
      }
      /* A host inside another is asked once, as part of the outer one. */
      if (host.parentElement && host.parentElement.closest("[data-draft-host][id]")) {
        continue;
      }
      if (holdsUnsavedInput(host) || holdsRefusedText(host)) {
        return true;
      }
    }
    return false;
  }

  /* «Majanduspoliitika ülevaade» (docs/adr/0199 §3): the composer's form is
     the draft and nothing else keeps it, so a composed or changed draft
     (`data-report-dirty`, set by the server on a posted draft and by ux.js on
     any change) asks before the page is left — except for the form's own
     native submit, the download, which leaves the page where it is. */
  function holdsUnsavedReport() {
    var recent = Date.now() - submittedNatively.at < 2000 ? submittedNatively.form : null;
    var bodies = document.querySelectorAll("[data-report-dirty]");
    for (var i = 0; i < bodies.length; i += 1) {
      if (recent && bodies[i].closest("form") === recent) {
        continue;
      }
      return true;
    }
    return false;
  }

  /* «Uus teema» and «Muuda teemat» (`data-leave-guard`): the whole page is one
     unsaved draft until `Loo teema` or `Salvesta` succeeds, and nothing else
     keeps it. It is not a draft host:
     it is never inside a swap, so there is nothing to carry. It asks when
     - a control differs from how the server drew it (typed, ticked, chosen);
     - a file is staged into it (`#intake-failid`): the file has reached the
       server, but no Teema holds it until the form is saved;
     - the server refused the save (`data-draft-refused` on the form) and text
       is still there: the refusal re-rendered every answer as the default,
       so the first test sees nothing, yet none of it was saved.
     Not on its own native submit, which is the person saving it. */
  function holdsUnsavedPage() {
    var recent = Date.now() - submittedNatively.at < 2000 ? submittedNatively.form : null;
    var forms = document.querySelectorAll("form[data-leave-guard]");
    for (var i = 0; i < forms.length; i += 1) {
      var form = forms[i];
      if (form === recent) {
        continue;
      }
      if (
        holdsUnsavedInput(form) ||
        form.querySelector("#intake-failid .dropzone__file") ||
        (form.hasAttribute("data-draft-refused") && holdsRefusedText(form))
      ) {
        return true;
      }
    }
    return false;
  }

  /* Reloading «Uus teema» (`data-draft-text`) keeps the typed text (KO
     22.12.2026) — not «Muuda teemat», where the record may have moved on and the
     old text would go over it unseen: what the
     visible text boxes held is put in this tab's `sessionStorage` on the way
     out and written back only when the page comes in as a reload. Read once and
     removed; any other way in starts empty. Choices, chips and files are not
     carried: they have state beside the box that a value alone would not
     bring back. */
  var DRAFT_TEXT_KEY = "juristid.uusTeema.tekst";

  function draftTextBoxes(form) {
    return Array.prototype.filter.call(
      form.querySelectorAll("input[type=text][name], input:not([type])[name], textarea[name]"),
      function (box) {
        return box.offsetParent !== null && !box.readOnly && !box.disabled;
      }
    );
  }

  window.addEventListener("pagehide", function () {
    var form = document.querySelector("form[data-draft-text]");
    if (!form || (submittedNatively.form === form && Date.now() - submittedNatively.at < 2000)) {
      return;
    }
    var texts = {};
    draftTextBoxes(form).forEach(function (box) {
      if (box.value !== box.defaultValue) {
        texts[box.name] = box.value;
      }
    });
    try {
      if (Object.keys(texts).length) {
        window.sessionStorage.setItem(DRAFT_TEXT_KEY, JSON.stringify(texts));
      } else {
        window.sessionStorage.removeItem(DRAFT_TEXT_KEY);
      }
    } catch (error) {
      /* No storage: a reload starts empty, as it did. */
    }
  });

  function restoreDraftText() {
    var form = document.querySelector("form[data-draft-text]");
    if (!form) {
      return;
    }
    var texts = null;
    var reloaded = false;
    try {
      texts = JSON.parse(window.sessionStorage.getItem(DRAFT_TEXT_KEY) || "null");
      window.sessionStorage.removeItem(DRAFT_TEXT_KEY);
      var entry = window.performance.getEntriesByType("navigation")[0];
      reloaded = Boolean(entry && entry.type === "reload");
    } catch (error) {
      return;
    }
    if (!texts || !reloaded) {
      return;
    }
    draftTextBoxes(form).forEach(function (box) {
      if (typeof texts[box.name] === "string" && box.value === box.defaultValue) {
        box.value = texts[box.name];
        box.dispatchEvent(new Event("input", { bubbles: true }));
        box.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
  }

  /* ---- «Muuda teemat» keeps the way back to the list ---------------------
   * While the Teema page shows «Tagasi tulemustesse», every link from it to its
   * own edit page carries that list's address along (`?tagasi=…`), so the link
   * is there again after `Salvesta` or `Tühista` (app/matters/return_link.py).
   * On the click, because the header that holds the link is redrawn by saves
   * while the way back stands outside it. */
  function carryReturnLink(event) {
    var link = event.target && event.target.closest ? event.target.closest("a[href]") : null;
    var back = document.querySelector(".teema__return a[href]");
    if (!link || !back) {
      return;
    }
    var to = new URL(link.href, window.location.href);
    if (to.origin === window.location.origin && to.pathname === window.location.pathname + "muuda/") {
      to.searchParams.set("tagasi", back.getAttribute("href"));
      link.href = to.href;
    }
  }
  document.addEventListener("click", carryReturnLink, true);
  document.addEventListener("auxclick", carryReturnLink, true);

  /* ---- A text box grows with its text ------------------------------------
   * When the text no longer fits, the box gets taller, up to most of the
   * window; past that it scrolls. It never gets shorter by itself, and a box
   * somebody cannot see is left alone until it is typed in. */
  function growTextBox(box) {
    if (box.scrollHeight <= box.clientHeight) {
      return;
    }
    var limit = Math.round(window.innerHeight * 0.6);
    var wanted = box.scrollHeight + box.offsetHeight - box.clientHeight;
    if (box.offsetHeight < limit) {
      box.style.height = Math.min(wanted, limit) + "px";
    }
  }
  function growTextBoxes(root) {
    root.querySelectorAll("textarea").forEach(growTextBox);
  }
  document.addEventListener("input", function (event) {
    if (event.target && event.target.tagName === "TEXTAREA") {
      growTextBox(event.target);
    }
  });
  growTextBoxes(document);
  document.addEventListener("htmx:afterSettle", function (event) {
    if (event.target && event.target.querySelectorAll) {
      growTextBoxes(event.target);
    }
  });

  /* Asked from the page's one `beforeunload` listener, below the note's flush. */
  function askBeforeLeaving(event) {
    /* A download click excuses the one unload it starts, and only that one. */
    var downloading = Date.now() - downloadClickedAt < 2000;
    downloadClickedAt = 0;
    if (downloading || (!holdsTextNobodySaved() && !holdsUnsavedReport() && !holdsUnsavedPage())) {
      return;
    }
    event.preventDefault();
    /* Older engines ask for a value; the text itself is never shown. */
    event.returnValue = "";
  }

  /* ---- A save must not throw the keyboard back to the top ---------------
   * Every capture on a Teema is an htmx swap, and a swap destroys the element
   * that had focus. The browser's answer to that is `document.body`, so a
   * keyboard user who saved a Märge on a file with thirty rows was returned to
   * the skip link and had to tab back down through the whole page — after
   * every single save, on the product's main loop (QA-018).
   *
   * One rule, applied where the swap happens, rather than a focus call written
   * into every form:
   *
   *   1. only when focus was actually lost. A swap that left focus inside a
   *      surviving element is already correct and must not be overridden;
   *   2. the swapped region's own landing mark where it declares one
   *      (`data-focus-after-save` — `Lisa teemale`, so the next action is one
   *      Tab away from where the last one was);
   *   3. otherwise the swapped element itself, which for a corrected
   *      chronology row is exactly the row that changed — and nothing at all
   *      when the swap replaced the element and the page declares no landing
   *      mark, because guessing would be worse than leaving focus alone.
   *
   * `preventScroll`, because the page has not moved and a browser scrolling to
   * "reveal" an element already on screen is the jump this is meant to avoid.
   *
   * A refusal is deliberately untouched: `_workspace_refusal` and its siblings
   * already put focus on the field that was wrong, which is more specific than
   * anything this could do.
   *
   * `afterSettle` rather than `afterSwap`. On `afterSwap` the replaced node is
   * still being torn down, and the browser resets focus to `body` *after* the
   * handler has run — so focusing there is immediately undone and the symptom
   * looks exactly like no handler at all.
   *
   * **Capture phase**, and that is not a detail either. An `outerHTML` swap
   * replaces the element the event is dispatched on, so by settle time it is
   * detached and the event has no path to bubble along — a listener on `body`
   * in the bubble phase never runs. Capture reaches it; measured, not assumed.
   */
  /* ---- Where a swap happened, for the two swaps that are not saves -------
   * ENG-095. The rule below was written for saves, and its one landing on a
   * Teema is `Lisa teemale`, near the top. Two swaps are not saves and lose
   * focus deep in the chronology:
   *
   *   - «Näita varasemaid» replaces itself with the older rows, so a keyboard
   *     user was sent up to `Lisa teemale` (a reader, who has no landing, to
   *     `body`) and the next Tab skipped every row just loaded;
   *   - «Kustuta» on a row re-renders the whole Teema column, and focus went
   *     to `Lisa teemale` from a row a page further down.
   *
   * So each remembers where it stood before the swap, and the settle handler
   * lands on the first row that arrived, or on the row that took the removed
   * one's place. Only a successful swap: a refusal keeps the field focus its
   * own handler gives it. */
  var placement = null;
  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail || {};
    var elt = detail.elt;
    if (!elt || !elt.closest || !detail.xhr || detail.xhr.status >= 300) {
      return;
    }
    if (elt.classList && elt.classList.contains("uxtl__older")) {
      placement = {
        kind: "inserted",
        parent: elt.parentNode,
        before: elt.previousElementSibling,
        target: detail.target,
      };
      return;
    }
    /* The removal re-renders `#teema-vaade`, so `detail.elt` is that target;
     * the form that asked is the request's own element. */
    var asker = detail.requestConfig && detail.requestConfig.elt;
    var form = asker && asker.closest ? asker.closest(".uxtl__removeform") : null;
    if (form) {
      var row = form.closest("article.uxtl__item");
      if (row) {
        placement = { kind: "neighbour", index: visibleRows().indexOf(row), target: detail.target };
      }
    }
  }, true);

  /* ---- «Seotud materjalid»: focus stays in the section (QA-13) ----------
   * Every decision in the section — `Lisa`, `Seo teemaga`, `×`, `Ei ole
   * seotud`, `Taasta soovitus`, `Näita veel` — answers with the whole section
   * (`hx-target="#seotud-materjalid"`, outerHTML). That destroys the control
   * that had focus, and the general rule below then searched the document for
   * the first landing mark, which is `Lisa teemale` near the top of the page:
   * a keyboard user who removed one relation in the rail had to find the
   * section again before removing the next.
   *
   * So before such a swap this remembers where the control stood, and after it
   * the landing is, in order:
   *
   *   1. the same control again, where it survived (a `data-related-*` mark
   *      on the control itself), or what stands in its place in the row under
   *      the suggestions (`Näita peidetud` becomes `Peida peidetud`);
   *   2. the row that took the acted-on row's place in the same list
   *      (`data-related-confirmed`, `data-related-stages`, the suggestion
   *      cards, the picker results), or the one before it when it was last —
   *      its first control, the title link;
   *   3. the section's own heading, made focusable for the purpose.
   *
   * Only a successful swap, as above: a refusal is somebody else's to focus.
   * The notice the section returns («Teemad on seotud.») is said through one
   * polite live region that exists *before* the swap — a `role="status"` node
   * that arrives already holding its text is not reliably announced — the
   * same visually hidden status pattern as `#global-search-status`. */
  var relatedPlacement = null;
  var relatedAnnouncer = null;

  var ensureRelatedAnnouncer = function () {
    if (relatedAnnouncer && document.contains(relatedAnnouncer)) {
      return relatedAnnouncer;
    }
    relatedAnnouncer = document.createElement("p");
    relatedAnnouncer.className = "visually-hidden";
    relatedAnnouncer.id = "seotud-materjalid-teade";
    relatedAnnouncer.setAttribute("role", "status");
    relatedAnnouncer.setAttribute("aria-live", "polite");
    document.body.appendChild(relatedAnnouncer);
    return relatedAnnouncer;
  };

  var relatedMark = function (element) {
    if (!element || !element.attributes) {
      return null;
    }
    for (var i = 0; i < element.attributes.length; i += 1) {
      var name = element.attributes[i].name;
      if (name.indexOf("data-related-") === 0) {
        return "[" + name + "]";
      }
    }
    return null;
  };

  var firstVisibleControl = function (root) {
    var controls = root.querySelectorAll("a[href], button:not([disabled]), summary, input:not([type=hidden])");
    for (var i = 0; i < controls.length; i += 1) {
      if (controls[i].getClientRects().length) {
        return controls[i];
      }
    }
    return null;
  };

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail || {};
    var target = detail.target;
    if (!target || target.id !== "seotud-materjalid" || !detail.xhr || detail.xhr.status >= 300) {
      return;
    }
    var asker = (detail.requestConfig && detail.requestConfig.elt) || detail.elt;
    var place = { target: target, control: null, more: false, list: null, index: -1 };
    if (asker && asker.closest) {
      place.control = asker.matches && asker.matches("a, button") ? relatedMark(asker) : null;
      place.more = Boolean(asker.closest(".relatedmaterials__more"));
      var item = asker.closest("li");
      var list = item ? item.parentElement : null;
      var listMark = list && list.matches && list.matches("ul, ol") ? relatedMark(list) : null;
      if (item && listMark && target.contains(item)) {
        place.list = listMark;
        place.index = Array.prototype.indexOf.call(list.children, item);
      }
    }
    relatedPlacement = place;
    ensureRelatedAnnouncer();
  }, true);

  var relatedLanding = function (place) {
    var section = document.getElementById("seotud-materjalid");
    if (!section) {
      return null;
    }
    if (place.control) {
      var same = section.querySelector(place.control);
      if (same && same.getClientRects().length) {
        return same;
      }
    }
    /* `Näita peidetud` answers with `Peida peidetud` in its place, and `Näita
     * veel` with whatever of that row is left. */
    var more = place.more ? section.querySelector(".relatedmaterials__more") : null;
    var moreControl = more ? firstVisibleControl(more) : null;
    if (moreControl) {
      return moreControl;
    }
    if (place.list && place.index >= 0) {
      var list = section.querySelector(place.list);
      var rows = list ? list.children : [];
      for (var i = Math.min(place.index, rows.length - 1); i >= 0; i -= 1) {
        var landing = firstVisibleControl(rows[i]);
        if (landing) {
          return landing;
        }
      }
    }
    return section.querySelector("#seotud-materjalid-heading") || section;
  };

  var announceRelated = function () {
    var section = document.getElementById("seotud-materjalid");
    var notice = section && section.querySelector("[data-related-notice]");
    var text = notice ? notice.textContent.replace(/\s+/g, " ").trim() : "";
    if (!text) {
      return;
    }
    var region = ensureRelatedAnnouncer();
    /* Emptied first, then filled on the next turn, so the same sentence twice
     * in a row («Teemad on seotud.» after two links) is announced twice. */
    region.textContent = "";
    window.setTimeout(function () {
      region.textContent = text;
    }, 50);
  };

  /* A chronology row is `display: contents` — the grid lays out its children
   * directly — so the row itself has no box and cannot hold focus. The landing
   * is inside it: its first visible control, or else its first visible part,
   * made focusable for the purpose. */
  var focusableIn = function (row) {
    var controls = row.querySelectorAll("a[href], button:not([disabled]), summary");
    for (var i = 0; i < controls.length; i += 1) {
      if (controls[i].getClientRects().length) {
        return controls[i];
      }
    }
    var parts = row.children;
    for (var j = 0; j < parts.length; j += 1) {
      if (parts[j].getClientRects().length && parts[j].getAttribute("aria-hidden") !== "true") {
        return parts[j];
      }
    }
    return null;
  };

  var visibleRows = function () {
    return Array.prototype.filter.call(document.querySelectorAll("article.uxtl__item"), function (row) {
      return focusableIn(row) !== null;
    });
  };

  var placedLanding = function (place) {
    if (place.kind === "inserted") {
      var node = place.before ? place.before.nextElementSibling : place.parent && place.parent.firstElementChild;
      while (node && document.contains(node)) {
        var row = node.matches && node.matches("article.uxtl__item")
          ? node
          : node.querySelector && node.querySelector("article.uxtl__item");
        var landing = row ? focusableIn(row) : null;
        if (landing) {
          return landing;
        }
        node = node.nextElementSibling;
      }
      return null;
    }
    var rows = visibleRows();
    if (!rows.length || place.index < 0) {
      return null;
    }
    return focusableIn(rows[Math.min(place.index, rows.length - 1)]);
  };

  document.body.addEventListener("htmx:afterSettle", function (event) {
    var target = event.detail && event.detail.target;
    if (!target || !target.querySelector) {
      return;
    }
    /* **A swap nobody asked for moves no focus.** A fragment the page fetches
     * on its own after loading (the commencement bell's count, docs/adr/0188)
     * settles while focus is still on `body` — which reads as "lost" below —
     * and focusing it would make the bell, not the skip link, the first
     * thing a keyboard reaches. Such a target says so with
     * `data-background-swap`. */
    if (target.closest && target.closest("[data-background-swap]")) {
      return;
    }
    /* «Seotud materjalid» (QA-13, above): its own swap only, read and cleared
     * here whether or not focus was lost, and its notice announced either way. */
    var related = relatedPlacement && relatedPlacement.target === target ? relatedPlacement : null;
    if (related) {
      relatedPlacement = null;
      announceRelated();
    }
    /* Focus counts as lost when it is on nothing, on the document, or on an
     * element the swap has just detached. The last case is the common one and
     * was missed at first: the browser moves focus to `body` only *after* the
     * removed node is gone, so at `afterSwap` the old button is often still
     * `document.activeElement` while no longer being in the document. */
    var active = document.activeElement;
    var lost =
      !active ||
      active === document.body ||
      active === document.documentElement ||
      !document.contains(active);
    if (!lost) {
      if (placement && placement.target === target) {
        placement = null;
      }
      return;
    }
    /* Only the swap that recorded it: another request settling in between
     * must neither use nor discard it. */
    var place = placement && placement.target === target ? placement : null;
    if (place) {
      placement = null;
    }
    if (related && !place) {
      var relatedTo = relatedLanding(related);
      if (relatedTo) {
        /* A control is focusable as it is; only the heading (or the section
         * itself) needs `tabindex="-1"`, which takes nothing out of the Tab
         * order and so traps nothing. */
        if (!relatedTo.matches("a[href], button, summary, input") && !relatedTo.hasAttribute("tabindex")) {
          relatedTo.setAttribute("tabindex", "-1");
        }
        /* No scroll where it is already on screen — the jump this avoids —
         * and the browser's own reveal where the new section is shorter and
         * the landing ended up above the viewport. */
        var box = relatedTo.getBoundingClientRect();
        var onScreen = box.bottom > 0 && box.top < (window.innerHeight || document.documentElement.clientHeight);
        try {
          relatedTo.focus({ preventScroll: onScreen });
        } catch (error) {
          relatedTo.focus();
        }
        return;
      }
    }
    var placed = place ? placedLanding(place) : null;
    if (placed) {
      if (!placed.hasAttribute("tabindex")) {
        placed.setAttribute("tabindex", "-1");
      }
      try {
        placed.focus({ preventScroll: true });
      } catch (error) {
        placed.focus();
      }
      return;
    }
    /* **Search the live document where the swapped element is gone.**
     *
     * An `outerHTML` swap replaces the element the event carries, so
     * `detail.target` is the *old* node: detached, still answering
     * `querySelector`, and still holding a stale copy of everything inside it.
     * Focusing something found in there does nothing at all — the symptom is
     * a handler that demonstrably runs and demonstrably has no effect.
     */
    var root = document.contains(target) ? target : document;
    var landing = root.querySelector("[data-focus-after-save]");
    if (!landing && root !== document) {
      landing = root;
    }
    if (!landing) {
      return;
    }
    if (!landing.hasAttribute("tabindex")) {
      landing.setAttribute("tabindex", "-1");
    }
    try {
      landing.focus({ preventScroll: true });
    } catch (error) {
      landing.focus();
    }
  }, true);

  "use strict";

  /* ---- Ctrl/Cmd+K focuses the global search ------------------------------
   * Focus, not a command palette. The field is already visible on every page;
   * the shortcut saves a reach for the mouse and nothing more.
   */
  document.addEventListener("keydown", function (event) {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      var field = document.getElementById("global-search");
      if (field) {
        event.preventDefault();
        field.focus();
        field.select();
      }
    }
  });

  /* ---- Uus teema: a "Muu" chip reveals its own text field ---------------
   * Progressive enhancement only. Without JavaScript the box is rendered by
   * the server in the state the answer puts it in and the form still works —
   * the server decides what "Muu" means, not this (Stage-2E.1 brief 20,
   * OIGUSAKT_UUS_TEEMA_DESIGN §16).
   *
   * Two fields now use the pattern, so it is written once. Valdkond's "Muu" is
   * a checkbox that is not a PolicyArea; Õigusakt's is a real vocabulary row.
   * That difference matters to the server and not at all to this: both are a
   * checkbox that shows a known block.
   *
   * **Several chips may open one block.** Õigusakt's reviewed vocabulary has
   * two rows meaning "some other kind" — Muu siseriiklik and Muu ELi dokument
   * — and an older Matter may hold version 1.0's Muu besides, so the hook is
   * `data-reveals` rather than an id: an id is unique and there are several of
   * these. The block is open while *any* of them is ticked, which is the same
   * rule the server renders with (`other_instrument_open`, docs/adr/0090).
   */
  safeInit("muu-reveal", function () {
    [
      ["#valdkond-muu input[type=checkbox]", "valdkond-muu-tekst"],
      ['[data-reveals="oigusakt-muu-tekst"] input', "oigusakt-muu-tekst"]
    ].forEach(function (pair) {
      var chips = document.querySelectorAll(pair[0]);
      var revealed = document.getElementById(pair[1]);
      if (!chips.length || !revealed) {
        return;
      }
      var anyChecked = function () {
        return Array.prototype.some.call(chips, function (chip) {
          return chip.checked;
        });
      };
      var syncOther = function (event) {
        var open = anyChecked();
        revealed.hidden = !open;
        /* On the initial sync, and on the tick that opened it — never on the
           untick of a second chip while a first stays ticked, which would pull
           the caret out of whatever somebody is typing in. The first of those two
           is the behaviour this had before there was more than one chip: a
           refused save comes back with the box open and the caret in it. */
        if (open && (!event || (event.target && event.target.checked))) {
          var input = revealed.querySelector("input");
          if (input) {
            input.focus();
          }
        }
      };
      /* Õigusakt is a radio group since the one-instrument rule (docs/adr/0070,
         amendment of 2026-10-09). Choosing another radio unticks a `Muu` one
         without a `change` on it, so the whole group is listened to — every
         input sharing a name with a revealing chip. */
      var listened = new Set();
      Array.prototype.forEach.call(chips, function (chip) {
        var group = chip.type === "radio" && chip.form
          ? chip.form.querySelectorAll('input[name="' + chip.name + '"]')
          : [chip];
        Array.prototype.forEach.call(group, function (input) {
          if (!listened.has(input)) {
            listened.add(input);
            input.addEventListener("change", syncOther);
          }
        });
      });
      syncOther();
    });
  });

  /* ---- «Muu»: `Millal?` says today when the form is opened ---------------
   * A fresh `+ Lisa · Muu` form is drawn with today's day (owner, 2026-10-19),
   * but the Teema page can stay open overnight: the day the server drew is
   * then yesterday. So when a panel is opened, when anything in its form takes
   * focus and as it is saved, every box marked `data-today-default` that still holds what it was
   * drawn with is set to today **in Tallinn**, whatever the computer's own
   * zone. Its default moves with it, so the box does not read as unsaved input
   * to the drafts carried across a swap. A day somebody typed or picked is
   * never touched, and a refusal redisplays without the marker. Without
   * scripting the server's day stands. */
  function tallinnToday() {
    try {
      var parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: "Europe/Tallinn",
        year: "numeric",
        month: "numeric",
        day: "numeric",
      }).formatToParts(new Date());
      var part = function (type) {
        for (var i = 0; i < parts.length; i += 1) {
          if (parts[i].type === type) {
            return String(Number(parts[i].value));
          }
        }
        return "";
      };
      var day = part("day");
      var month = part("month");
      var year = part("year");
      return day && month && year ? day + "." + month + "." + year : "";
    } catch (error) {
      return "";
    }
  }

  function renewTodayDefaults(scope) {
    if (!scope || !scope.querySelectorAll) {
      return;
    }
    var boxes = scope.matches && scope.matches("[data-today-default]")
      ? [scope]
      : scope.querySelectorAll("[data-today-default]");
    var today = null;
    Array.prototype.forEach.call(boxes, function (box) {
      if (box.value !== box.defaultValue) {
        return;
      }
      today = today === null ? tallinnToday() : today;
      if (today && box.value !== today) {
        box.defaultValue = today;
        box.value = today;
      }
    });
  }

  /* The same day as a `Date`, for the calendar; the computer's own day only
   * where the browser cannot tell the time in Tallinn. */
  function tallinnDate() {
    return parseEstonian(tallinnToday()) || new Date();
  }

  document.addEventListener("change", function (event) {
    var pick = event.target;
    if (pick && pick.matches && pick.matches("input[data-addpick]") && pick.checked) {
      renewTodayDefaults(document.getElementById(pick.getAttribute("aria-controls") || ""));
    }
  });

  /* Any control of the form, not only the day box: a panel left open
     overnight is typed into and saved without the day ever being touched. */
  document.addEventListener("focusin", function (event) {
    var form = event.target && event.target.closest ? event.target.closest("form") : null;
    if (form && form.querySelector("[data-today-default]")) {
      renewTodayDefaults(form);
    }
  });

  /* And once more as the save leaves — capture, so before htmx reads the form. */
  document.addEventListener(
    "submit",
    function (event) {
      var form = event.target;
      if (form && form.querySelector && form.querySelector("[data-today-default]")) {
        renewTodayDefaults(form);
      }
    },
    true,
  );

  /* ---- Uus teema: say which files are about to be uploaded --------------
   * A file input shows "3 files" and nothing about which three. This lists
   * them before saving, with the size and a way to take one back off, so a
   * wrong pick is visible and reversible while it is still free — after the
   * save each of these is an immutable version and removing it is a different
   * kind of act (app/documents, Uus teema redesign §9).
   */
  safeInit("uus-teema-files", function () {
    var fileInput = document.getElementById("id_files");
    var fileList = document.getElementById("valitud-failid");
    if (!fileInput || !fileList) {
      return;
    }
    /* The list of chosen files, their display titles, their `×` and what a
       drop adds are the shared upload queue's (static/js/ux.js,
       `uploadQueue`) — one implementation for this form and every
       workspace panel. What is left here is the held list and the
       staging island, both of which only this form has. */

    /* Taking a held file back off. The row carries the hidden `pending` key, so
       removing the row is what stops the next attempt resuming it — there is
       nothing to tell the server, because the key simply stops being posted.

       Enhancement, like the × beside a freshly chosen file: with scripting off
       neither control exists and both lists are still correct. */
    var heldList = document.getElementById("hoitud-failid");
    if (heldList) {
      heldList.addEventListener("click", function (event) {
        var button = event.target.closest ? event.target.closest("[data-drop-held]") : null;
        if (!button) {
          return;
        }
        var row = button.closest(".dropzone__file");
        if (row) {
          row.remove();
        }
        heldList.hidden = heldList.querySelectorAll(".dropzone__file").length === 0;
        fileInput.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }


    /* ---- Uus teema: read the files while the form is still open ----------
     * Choosing a file uploads it before the Teema exists, the extraction
     * worker reads it behind the same scan gate as every other file, and what
     * the rules find appears on this form while somebody is still filling it
     * in (app/matters/intake_staging.py, docs/adr/0064).
     *
     * An enhancement, and it fails safely in both directions. With no
     * `fetch`, no `FormData` or no URLs on the dropzone there is no island at
     * all, and the input posts its files to `Loo teema` exactly as it always
     * did. When an upload fails the bytes stay in the input, so that ordinary
     * path still carries them — the island going wrong costs the suggestions,
     * never the file.
     *
     * The one rule that governs everything below: **a suggestion never
     * overwrites a person.** Extraction is asynchronous, so an answer can
     * arrive seconds after somebody has typed a title or ticked a sender, and
     * a control that is not empty — or that has been touched at all — is left
     * exactly as it is. The server says what it *would* fill; this decides
     * whether it still may (task §10).
     */
    var dropzone = fileInput.closest(".dropzone");
    var stageUrl = dropzone && dropzone.getAttribute("data-intake-url");
    var statusUrl = dropzone && dropzone.getAttribute("data-intake-status-url");
    var removeUrl = dropzone && dropzone.getAttribute("data-intake-remove-url");
    var createForm = fileInput.closest("form");
    if (stageUrl && statusUrl && removeUrl && createForm && window.FormData && window.fetch) {
      /* Slow enough to be a poll rather than a load, and bounded: after this
         many the page stops asking. Nothing is blocked while it waits — the
         file is already safe and `Loo teema` is already pressable — so the
         cost of stopping early is a suggestion, not a workflow (task §22). */
      var POLL_MS = 1200;
      var MAX_POLLS = 60;
      var polls = 0;
      var pollTimer = null;
      var abandoned = false;
      /* Consecutive failed status requests. One is a dropped packet; three in a
         row is a page that should stop pretending it is still being answered. */
      var failures = 0;
      var MAX_FAILURES = 3;

      /* The six controls a suggestion may fill.
         `title` is here and is not on `Muuda teemat`, which is the one rule
         that differs between the two surfaces. On a saved Matter nothing can
         tell a title a person wrote from one intake derived, so none is ever
         replaced; on this form there is no saved title, and this island can
         see the thing the record never could — whether the box is empty and
         whether anybody has been near it. `fill` below refuses on either
         count, so a machine title only ever lands in a box nobody has touched
         (app/matters/intake_suggestions/prefill.py, task §12). */
      var FILLABLE = [
        "title",
        "source_organisations",
        "response_deadline",
        "track",
        "legal_instruments",
        "policy_areas",
      ];
      /* Which of them the person has been near, and what we last wrote into
         each. The second is what lets a later answer replace an *earlier
         answer* while never replacing a person: a control still holding
         exactly what we put in it is still empty as far as they are
         concerned. */
      var touched = {};
      var autofilled = {};
      /* Files already sent. A `change` event is dispatched by the × control,
         by the held-file list and by our own clearing of the input, so
         "something changed" is not the question — "which of these has the
         server not got" is. */
      var sent = new WeakSet();

      var token = function () {
        var field = createForm.querySelector('input[name="intake"]');
        return field ? field.value : "";
      };
      var csrf = function () {
        var field = createForm.querySelector('input[name="csrfmiddlewaretoken"]');
        return field ? field.value : "";
      };
      var controlsFor = function (name) {
        return Array.prototype.slice.call(
          createForm.querySelectorAll('[name="' + name + '"], [name="' + name + '_other"]')
        );
      };
      var sameSet = function (left, right) {
        return (
          left.length === right.length &&
          left.every(function (value) {
            return right.indexOf(value) !== -1;
          })
        );
      };

      /* Touched, generously. Any real interaction anywhere inside the field a
         control lives in counts — a chip, its label, the date picker's own
         button — because the cost of being wrong in that direction is one
         suggestion nobody was offered, and the cost of being wrong in the
         other is somebody's typing disappearing. */
      var markTouched = function (event) {
        if (!event.isTrusted || !event.target.closest) {
          return;
        }
        var within = event.target.closest(".field, fieldset");
        if (!within) {
          return;
        }
        FILLABLE.forEach(function (name) {
          if (within.querySelector('[name="' + name + '"], [name="' + name + '_other"]')) {
            touched[name] = true;
          }
        });
      };
      ["input", "change", "click"].forEach(function (type) {
        createForm.addEventListener(type, markTouched, true);
      });

      /* «Kasuta» is a choice, and it is made outside the field it writes into,
         so the listener above cannot see it. Pressing it settles that field: a
         later answer must not take back what somebody has just accepted.

         **Pressing it a second time settles it just as firmly.** Withdrawing a
         suggestion is a decision too — «not that one» — and a poll that
         re-applied it a second later would be the reader overruling a person,
         which is the one thing this island may never do. Both presses land
         here, both set `touched`, and neither blocks the button itself: an
         explicit click always writes, whatever this flag says
         (task §1.3, docs/adr/0064 amended 2026-09-12). */
      createForm.addEventListener(
        "click",
        function (event) {
          var use = event.target.closest ? event.target.closest("[data-suggest-for]") : null;
          if (use) {
            touched[use.getAttribute("data-suggest-for")] = true;
          }
        },
        true
      );

      /* The other control that answers the same question.

         Saatja and Adressaat each have two: the chips, which are the real form
         controls for every institution in the catalogue, and a hidden field
         carrying a body the catalogue does not hold — what `+` writes. They sit
         inside one picker, so the pairing is already in the document and does
         not need a second list here to keep in step.

         A typed name is an answer. It used to read as none, because emptiness
         was asked of the chips alone: a person who typed a sender, pressed `+`
         and was then refused by some other field came back to a page whose
         chips were all unticked, and the suggestion was applied over the top
         (R2-03, app/matters/intake_suggestions/analysis.py `has_sender`). */
      var answeredElsewhere = function (controls) {
        return controls.some(function (control) {
          var picker = control.closest ? control.closest("[data-orgfind]") : null;
          if (!picker) {
            return false;
          }
          var typedField = picker.querySelector("[data-orgfind-typed]");
          return !!(typedField && (typedField.value || "").trim());
        });
      };

      var fill = function (name, values) {
        if (touched[name]) {
          return;
        }
        var controls = controlsFor(name);
        if (!controls.length) {
          return;
        }
        if (answeredElsewhere(controls)) {
          return;
        }
        var boxes = controls.filter(function (control) {
          return control.type === "checkbox" || control.type === "radio";
        });
        var text = controls.filter(function (control) {
          return control.type !== "checkbox" && control.type !== "radio";
        })[0];
        var previous = autofilled[name] || [];

        /* A radio group holds one answer — `Õigusakt` since docs/adr/0070's
           amendment of 2026-10-09 — so two proposals for it are a conflict,
           and a conflict fills nothing: ticking both would silently keep the
           last. */
        if (boxes.length && values.length > 1 && boxes.every(function (box) {
          return box.type === "radio";
        })) {
          return;
        }

        if (boxes.length) {
          var checked = boxes
            .filter(function (box) {
              return box.checked && box.value !== "";
            })
            .map(function (box) {
              return box.value;
            });
          /* Empty, or holding exactly what this put there last time. Anything
             else is somebody's choice. */
          if (checked.length && !sameSet(checked, previous)) {
            return;
          }
          /* What the browser fills reads as chosen, because that is what
             happened: something put those values there and the page knows what.
             Recorded before the write, so the baseline underneath is the
             person's own empty field and not this answer
             (static/js/app.js `suggestionAdopt`). */
          if (values.length) {
            suggestionAdopt(createForm, name, values, true);
          }
          boxes.forEach(function (box) {
            var wanted = values.indexOf(box.value) !== -1;
            if (box.checked === wanted) {
              return;
            }
            /* Only ever tick what is proposed, or untick what this ticked. A
               box somebody else's answer left behind is not ours to clear. */
            if (wanted || previous.indexOf(box.value) !== -1) {
              box.checked = wanted;
              box.dispatchEvent(new Event("change", { bubbles: true }));
            }
          });
          autofilled[name] = values.slice();
          return;
        }

        if (!text) {
          return;
        }
        var current = (text.value || "").trim();
        if (current && current !== (previous[0] || "")) {
          return;
        }
        if (values.length && values[0]) {
          suggestionAdopt(createForm, name, [values[0]], true);
        }
        text.value = values[0] || "";
        text.dispatchEvent(new Event("input", { bubbles: true }));
        text.dispatchEvent(new Event("change", { bubbles: true }));
        autofilled[name] = values.slice();
      };

      var applyPrefill = function (scope) {
        var wanted = {};
        (scope || document).querySelectorAll("[data-prefill-for]").forEach(function (marker) {
          var name = marker.getAttribute("data-prefill-for");
          wanted[name] = wanted[name] || [];
          wanted[name].push(marker.getAttribute("data-prefill-value") || "");
        });
        /* Per field, not per value: Valdkonnad may propose three, and asking
           "is this control still empty" once per value would answer no after
           the first of them. */
        Object.keys(wanted).forEach(function (name) {
          fill(name, wanted[name]);
        });
      };

      /* One answer, two places. The staging routes render both halves and this
         puts each where it belongs by id — the file rows inside the dropzone,
         the suggestions above the fields they are about. */
      var applyFragment = function (source, options) {
        /* Either the answer's text or a document already parsed from it. The
           upload path parses first, because it has to look at what the server
           kept before deciding whether to empty the file input; the poll and
           the remove path have no such question and hand the text straight in.
           One function, so the two can never diverge about which element goes
           where. */
        var parsed =
          typeof source === "string"
            ? new DOMParser().parseFromString(source, "text/html")
            : source;
        /* A refusal outlives the poll. The stage response says which file
           was not taken and why, and the file input has been emptied of the
           ones that were — so that sentence is the only trace the refused
           file leaves. The status poll a second later renders the same panel
           from the session, which knows nothing of a file it never held, and
           replacing the panel wholesale wiped the sentence before anybody had
           read it: the page then said «1 valitud» about two files chosen and
           nothing else. So the poll and the remove path carry a standing
           warning over; only a new upload's own answer replaces it. */
        var keepWarning = !!(options && options.keepWarning);
        /* The display titles confirmed on staged rows, by name, so a poll
           that re-renders the list never takes back what somebody wrote — and
           a title still being edited, so the box comes back open with what
           has been typed so far (static/js/ux.js `openTitleEdit`). */
        var typedTitles = {};
        Array.prototype.forEach.call(
          document.querySelectorAll("#intake-failid [data-staged-title]"),
          function (box) {
            typedTitles[box.name] = box.value;
          }
        );
        var editing = null;
        var openEditor = document.querySelector("#intake-failid [data-title-edit-input]");
        var editedTitle = openEditor && openEditor.closest("[data-title-edit]");
        var editedName = editedTitle && editedTitle.querySelector("[data-staged-title]");
        if (editedName && document.activeElement === openEditor) {
          editing = {
            name: editedName.name,
            value: openEditor.value,
            start: openEditor.selectionStart,
            end: openEditor.selectionEnd,
          };
        }
        ["intake-failid", "intake-panel"].forEach(function (id) {
          var incoming = parsed.getElementById(id);
          var existing = document.getElementById(id);
          if (incoming && existing) {
            if (keepWarning && id === "intake-panel") {
              var standing = existing.querySelector(".intakepanel__state--warn");
              if (standing && !incoming.querySelector(".intakepanel__state--warn")) {
                var uploadingNotice = incoming.querySelector(".intakepanel__uploading");
                var kept = standing.cloneNode(true);
                if (uploadingNotice && uploadingNotice.parentNode) {
                  uploadingNotice.parentNode.insertBefore(kept, uploadingNotice.nextSibling);
                } else {
                  incoming.insertBefore(kept, incoming.firstChild);
                }
              }
            }
            existing.replaceWith(document.importNode(incoming, true));
          }
        });
        Array.prototype.forEach.call(
          document.querySelectorAll("#intake-failid [data-staged-title]"),
          function (box) {
            if (Object.prototype.hasOwnProperty.call(typedTitles, box.name)) {
              box.value = typedTitles[box.name];
              /* The row's text follows its hidden value (ux.js). */
              box.dispatchEvent(new Event("change", { bubbles: true }));
            }
            if (editing && box.name === editing.name) {
              var opener = box.closest("[data-title-edit]");
              opener = opener && opener.querySelector("[data-title-edit-open]");
              if (opener) {
                opener.click();
                var reopened = document.activeElement;
                if (reopened && reopened.hasAttribute("data-title-edit-input")) {
                  reopened.value = editing.value;
                  reopened.setSelectionRange(editing.start, editing.end);
                }
              }
            }
          }
        );
        var panel = document.getElementById("intake-panel");
        if (panel) {
          bindSuggestionUse(panel);
          applyPrefill(panel);
        }
        /* The browser's own list and the chosen count are rebuilt from the
           input, which staging has just emptied, and from the staged rows that
           have taken its place. */
        fileInput.dispatchEvent(new Event("change", { bubbles: true }));
      };

      var uploading = function (on) {
        var notice = document.querySelector(".intakepanel__uploading");
        if (notice) {
          notice.hidden = !on;
        }
      };

      /* ---- The page stopped waiting, so it stops saying it is waiting ------
       *
       * This is the reported defect, and it is worth being precise about which
       * half of it lives here. A file staged on the deployed stack could never
       * be read at all, because nothing ever moved it past the malware gate
       * that used to stand in front of every parser (since removed) —
       * that is `app/documents/scanning.py`. But the browser gave up after
       * MAX_POLLS × POLL_MS ≈ 72 seconds and then simply `return`ed, leaving
       * the panel at `data-intake-state="reading"` with an animated spinner and
       * the words «Loen faili…» on screen. So somebody could sit in front of a
       * form for half an hour watching a page that had stopped asking anything
       * a minute in.
       *
       * A bounded poll loop is right and stays bounded. What changes is that
       * reaching the bound is an *outcome* with something to say, not a silent
       * exit: the spinner stops, the words become true, and the two things that
       * were always true — the file is staged, `Loo teema` works — are the ones
       * the person is left looking at (task §8).
       */
      var stall = function () {
        window.clearTimeout(pollTimer);
        var panel = document.getElementById("intake-panel");
        if (!panel || panel.getAttribute("data-intake-state") !== "reading") {
          return;
        }
        /* The same mechanism `Jätka ilma automaatse lugemiseta` uses, because
           it is the same situation reached by a different route: the page is no
           longer waiting for an answer. The words differ — one is a choice
           somebody made, the other is a thing that happened to them — and both
           are in the template with every other string on this page. */
        panel.setAttribute("data-intake-state", "stalled");
      };

      var schedule = function () {
        window.clearTimeout(pollTimer);
        var panel = document.getElementById("intake-panel");
        if (abandoned || !panel || panel.getAttribute("data-intake-state") !== "reading") {
          return;
        }
        if (polls >= MAX_POLLS) {
          stall();
          return;
        }
        pollTimer = window.setTimeout(function () {
          var current = token();
          if (!current) {
            return;
          }
          polls += 1;
          fetch(statusUrl + "?intake=" + encodeURIComponent(current), {
            credentials: "same-origin",
          })
            .then(function (response) {
              if (!response.ok || signedOut(response)) {
                throw new Error("status");
              }
              return response.text();
            })
            .then(function (html) {
              failures = 0;
              applyFragment(html, { keepWarning: true });
              schedule();
            })
            .catch(function () {
              /* Still quietly — no alarm, nothing to act on — but no longer
                 silently *and* for ever. A dropped request is retried; a
                 sequence of them means the answer is not coming through this
                 page, and continuing to animate a spinner over it would be the
                 same lie by a different cause. */
              failures += 1;
              if (failures >= MAX_FAILURES) {
                stall();
                return;
              }
              schedule();
            });
        }, POLL_MS);
      };

      /* One list at a time. The browser's own preview is rebuilt from
         `input.files` on every change and the staged list is rebuilt from the
         server's answer, so while staging is working there must be exactly one
         of them or the two disagree for as long as an upload takes — long
         enough for somebody to press a × belonging to the list that is about
         to be replaced. The browser's is the one that goes, because the
         server's can say something it cannot: whether the file has been read.

         If staging ever fails, this stops suppressing and the browser's list
         comes back, because from then on it is the only true account of what
         `Loo teema` will receive. */
      var stagingWorks = true;
      var inFlight = 0;
      /* The twenty-file cap is on the form's running total (staging's
         `room`), so ux.js's check counts what is already staged too — read
         live, so a staged file removed with its × gives its place back. */
      fileInput.uploadAlready = function () {
        var stagedNow = document.getElementById("intake-failid");
        return stagedNow ? stagedNow.querySelectorAll(".dropzone__file").length : 0;
      };
      var hideChosenList = function () {
        /* The shared upload queue (static/js/ux.js) renders this list and
           leaves it alone while it carries the mark set below. */
        fileList.removeAttribute("data-upload-queue-hidden");
        if (!stagingWorks) {
          return;
        }
        /* A held selection — too many files, too many bytes, a staging 413 —
           sent nothing, so the browser's list with its × is what lets it be
           cut down (QA01-N2). */
        var guard = window.JuristidUploads;
        if (!inFlight && guard && guard.check(fileInput).blocked) {
          return;
        }
        /* Only while there is something to suppress it *for*. A batch the
           server refused outright stages nothing and clears nothing, so the
           browser's own preview is the only true account of what `Loo teema`
           will receive — and hiding it would show an empty file area over an
           input that still holds a file, which is the defect the held-upload
           work was about, inverted. */
        var staged = document.getElementById("intake-failid");
        if (!inFlight && !(staged && staged.querySelectorAll(".dropzone__file").length)) {
          return;
        }
        fileList.setAttribute("data-upload-queue-hidden", "");
        fileList.textContent = "";
        fileList.hidden = true;
      };

      var send = function (files) {
        var data = new FormData();
        files.forEach(function (file) {
          data.append("files", file);
        });
        data.append("csrfmiddlewaretoken", csrf());
        /* Read here rather than when the files were chosen. A second pick
           while the first upload is still in flight must join the session the
           first one created, not open a second — two sessions would mean the
           form carrying one identifier and half the files being filed. */
        var current = token();
        if (current) {
          data.append("intake", current);
        }
        return fetch(stageUrl, { method: "POST", body: data, credentials: "same-origin" })
          .then(function (response) {
            /* A 400 carries the same fragment with the refusal on it, so it is
               read rather than thrown: the page has to be able to say which
               file was not taken and why. */
            if (response.status === 413) {
              /* The batch itself was refused (docs/adr/0182): said beside the
                 files, not taken for a broken staging (QA01-N2). */
              return response.text().then(function (text) {
                var refused = new Error("refused");
                var said = (text || "").trim();
                if (said.charAt(0) === "<") {
                  /* The whole-page 413 (templates/413.html): its sentence only. */
                  var lead = new DOMParser().parseFromString(said, "text/html").querySelector(".lead");
                  said = lead ? lead.textContent.trim() : "";
                }
                refused.refusal = said || "Valitud failid ületavad ühe saatmise piiri.";
                throw refused;
              });
            }
            if (signedOut(response) || (!response.ok && response.status !== 400)) {
              throw new Error("stage");
            }
            return response.text();
          })
          .then(function (html) {
            inFlight -= 1;
            var parsed = new DOMParser().parseFromString(html, "text/html");
            var staged = parsed.getElementById("intake-failid");
            var kept = staged ? staged.querySelectorAll(".dropzone__file").length : 0;
            /* Emptied only once the server actually has something. A file input
               cannot be refilled by any page, so clearing it before the answer
               arrived — or when the answer was that nothing was taken — would
               be the one way to actually lose somebody's file. */
            if (kept) {
              /* Only what staging has: a file held back for its size stays in
                 the input, named beside it, until it is removed (QA01-N3). */
              var left = Array.prototype.slice.call(fileInput.files || []).filter(function (file) {
                return !sent.has(file);
              });
              var rebuilt = null;
              if (left.length) {
                try {
                  rebuilt = new DataTransfer();
                  left.forEach(function (file) {
                    rebuilt.items.add(file);
                  });
                } catch (error) {
                  rebuilt = null;
                }
              }
              if (rebuilt) {
                fileInput.files = rebuilt.files;
                fileInput.dispatchEvent(new Event("change", { bubbles: true }));
              } else {
                /* Emptied all the same: what staging took must not be posted
                   a second time by `Loo teema`. A file it did not take, which
                   this browser cannot keep in the selection on its own, is
                   named beside the control for choosing again rather than
                   dropped without a word (QA-02 review A3). */
                fileInput.value = "";
                if (left.length && window.JuristidUploads && window.JuristidUploads.dropped) {
                  window.JuristidUploads.dropped(fileInput, left);
                }
              }
            }
            polls = 0;
            failures = 0;
            abandoned = false;
            applyFragment(parsed);
            schedule();
          })
          .catch(function (error) {
            if (error && error.refusal !== undefined && window.JuristidUploads) {
              /* Refused as a batch: nothing was staged and nothing is resent
                 by itself. Changing the selection lets it go again. */
              inFlight -= 1;
              uploading(false);
              files.forEach(function (file) {
                sent.delete(file);
              });
              window.JuristidUploads.refuse(fileInput, error.refusal);
              fileInput.dispatchEvent(new Event("change", { bubbles: true }));
              return;
            }
            /* The bytes are still in the input, so `Loo teema` still carries
               them and every one of them still becomes a Document. What is
               lost is the reading, which is help rather than data — and the
               browser's own preview comes back, because from here on it is
               what the save will actually receive. */
            inFlight -= 1;
            stagingWorks = false;
            uploading(false);
            fileInput.dispatchEvent(new Event("change", { bubbles: true }));
          });
      };

      /* Uploads run one at a time. Dropping a covering letter and then its
         annex a moment later is two gestures somebody makes without waiting,
         and in parallel the second would be sent before the first had created
         the session for it to join. */
      var queue = Promise.resolve();

      fileInput.addEventListener("change", function () {
        /* Captured now, not when the turn comes: by then the input may have
           been emptied by the upload in front of this one. A `change` is also
           dispatched by the × control, by the held-file list and by this
           module itself, so "what has the server not got" is the question
           rather than "did something change". */
        /* Never a file over the per-file ceiling, and nothing at all from a
           selection over the count or the total: those are said beside the
           control instead (static/js/ux.js, QA01-N2, QA01-N3). */
        var guard = window.JuristidUploads;
        var check = guard ? guard.check(fileInput) : null;
        var fresh = Array.prototype.slice.call(fileInput.files || []).filter(function (file) {
          return !sent.has(file) && !(check && check.tooLarge.indexOf(file) !== -1);
        });
        if (check && check.blocked) {
          fresh = [];
        }
        if (!fresh.length) {
          hideChosenList();
          return;
        }
        fresh.forEach(function (file) {
          sent.add(file);
        });
        /* Counted here rather than when the request starts, and that is the
           whole of what makes the two lists safe. The queue runs `send` a
           microtask later at the earliest, so between the pick and the request
           there would otherwise be a window in which the browser's list is
           still showing rows whose × belongs to a list that is about to be
           replaced — long enough for somebody to press one, and long enough
           for a browser driver to. */
        inFlight += 1;
        uploading(true);
        hideChosenList();
        queue = queue.then(function () {
          return send(fresh);
        });
      });

      /* `Loo teema` waits for an upload that is still on its way. The form
         carries the session from its first render (ENG-074), and the input is
         emptied only when the stage answer arrives, so a press mid-upload used
         to post both — the session the server had just staged the files into
         *and* the same files again — and every one became two Documents.

         Held until the queue settles, then submitted again by the same button.
         By then the input is empty if staging kept the files, or still holds
         them if it did not, so exactly one copy of each is sent either way.
         Bounded, because a stuck request must not strand a finished form: past
         the limit the post goes anyway and `matter_create` drops any chosen
         file this session had already staged under the same name and bytes. */
      var MAX_SUBMIT_WAIT_MS = 20000;
      var submitWaiting = false;
      var submitForced = false;
      createForm.addEventListener("submit", function (event) {
        if (submitForced || !(inFlight > 0)) {
          return;
        }
        event.preventDefault();
        if (submitWaiting) {
          return;
        }
        submitWaiting = true;
        var submitter = event.submitter || null;
        if (submitter) {
          submitter.disabled = true;
        }
        var released = false;
        /* Submitted again rather than let through, so a file picked while
           this one waited is waited for too: the listener sees it in flight
           and holds the press once more. Only the limit forces it past. */
        var release = function (forced) {
          if (released) {
            return;
          }
          released = true;
          window.clearTimeout(limit);
          submitWaiting = false;
          if (submitter) {
            submitter.disabled = false;
          }
          if (!createForm.requestSubmit) {
            createForm.submit();
            return;
          }
          submitForced = forced;
          try {
            createForm.requestSubmit(submitter);
          } finally {
            submitForced = false;
          }
        };
        var limit = window.setTimeout(function () {
          release(true);
        }, MAX_SUBMIT_WAIT_MS);
        var settle = function () {
          release(false);
        };
        queue.then(settle, settle);
      });

      dropzone.addEventListener("click", function (event) {
        var button = event.target.closest ? event.target.closest("[data-intake-remove]") : null;
        if (!button) {
          return;
        }
        var current = token();
        if (!current) {
          return;
        }
        var data = new FormData();
        data.append("csrfmiddlewaretoken", csrf());
        data.append("intake", current);
        data.append("fail", button.getAttribute("data-intake-remove"));
        fetch(removeUrl, { method: "POST", body: data, credentials: "same-origin" })
          .then(function (response) {
            if (signedOut(response)) {
              throw failedAs("sign-in");
            }
            if (!response.ok) {
              throw failedAs(response.status >= 500 ? "server" : "other");
            }
            return response.text();
          })
          .then(function (html) {
            clearFailure(button, document.getElementById("intake-failid"));
            /* The server decides what is left, what it now suggests and what
               `Loo teema` would file, all from one read — so the list and the
               suggestions cannot end up disagreeing about a file that is half
               gone (task §17). Taking one file off says nothing about the one
               that was refused, so that sentence stays. */
            applyFragment(html, { keepWarning: true });
            schedule();
          })
          .catch(function (error) {
            /* The file is still in the list, so the page says it was not
               taken off rather than leaving a × that seems to do nothing. */
            var list = document.getElementById("intake-failid");
            if (list) {
              showFailure(button, (error && error.failure) || "network", "POST", null, list);
            }
          });
      });

      createForm.addEventListener("click", function (event) {
        var skip = event.target.closest ? event.target.closest("[data-intake-skip]") : null;
        if (!skip) {
          return;
        }
        /* Not a cancellation: the file stays staged and still becomes evidence.
           This is for the person who can see the answer is not coming and would
           like the page to stop saying that it is (task §21). */
        abandoned = true;
        window.clearTimeout(pollTimer);
        var panel = document.getElementById("intake-panel");
        if (panel) {
          panel.setAttribute("data-intake-state", "abandoned");
        }
      });

      /* A refused save re-renders the page with its staged files and whatever
         had been found by then, so the island picks up where it left off
         rather than starting again. */
      var initial = document.getElementById("intake-panel");
      if (initial) {
        applyPrefill(initial);
        schedule();
      }
    }
  });

  /* ---- Uus teema: a restored form gets its warning back ------------------
   * `Sarnased teemad` recomputes on the fields that decide the answer and on
   * nothing else, which is right while somebody is typing and wrong the
   * moment the browser puts a finished form back on the screen.
   *
   * The reported workflow (QA-11): a lawyer fills the form, presses `Loo
   * teema`, lands on the new Teema and presses Back. The browser restores
   * every value they typed — and the suggestion region, which is
   * server-rendered empty and filled only by HTMX, comes back empty. No field
   * changed, so no trigger fires, and the page now says «nothing here
   * resembles this» about a form whose exact subject was filed a moment ago.
   * Pressing `Loo teema` again files it twice, and a Teema cannot be deleted.
   *
   * `pageshow` is the seam, because it is the one event that fires for *every*
   * way a page arrives: an ordinary render, a BFCache restore, and — measured
   * in Chromium 151 against this application — a history restore that rebuilds
   * the document and then puts the typed values back. This page sends
   * `Cache-Control: no-store`, so it is not BFCache-eligible at all and
   * `event.persisted` is **false** on the very navigation this fixes. Gating
   * on `persisted` would therefore have changed nothing, which is why the gate
   * below is the form's own contents instead.
   *
   * **The gate is one matching signal, not the engine's threshold.** The
   * question here is only «is there anything worth asking about», and the
   * server stays the authority on what qualifies: it is asked with the same
   * values `hx-include` would send and answers with the same weights, the same
   * threshold and the same permission filtering as every other time. A form
   * with nothing in it asks nothing, so an ordinary fresh `Uus teema` costs no
   * request — and a refused save, which re-renders this page with the answers
   * still in it, gets its suggestions back for the same reason a restored one
   * does.
   *
   * One listener, registered once per document, dispatching one event on one
   * element. Back, forward and back again is one refresh each, and the
   * debounced typing triggers are untouched.
   */
  safeInit("sarnased-restore", function () {
    /* The names the draft endpoint actually reads
       (app/related_materials/views.py::draft_suggestions) — its list rather
       than the trigger's, because the trigger names the fields worth
       *watching* while this names the fields worth *asking* about. */
    var MATCHING_FIELDS = [
      "title",
      "brief_summary",
      "policy_areas",
      "legal_instruments",
      "source_organisations",
      "addressee_organisation"
    ];

    function hasMatchingInput(form) {
      /* `FormData` reads exactly what `hx-include="closest form"` would send:
         ticked boxes only, no empty select, values as the browser restored
         them. Re-deriving that from `querySelectorAll` is how the two drift. */
      var data;
      try {
        data = new FormData(form);
      } catch (error) {
        return false;
      }
      return MATCHING_FIELDS.some(function (name) {
        return data.getAll(name).some(function (value) {
          return typeof value === "string" && value.trim() !== "";
        });
      });
    }

    window.addEventListener("pageshow", function () {
      var region = document.getElementById("sarnased-teemad");
      if (!region) {
        return;
      }
      var form = region.closest("form");
      if (!form || !hasMatchingInput(form)) {
        return;
      }
      /* Said to the region itself, so nothing else on the page can be woken by
         a page simply being shown. `hx-trigger` names this event beside the
         typing ones (templates/matters/matter_create.html). */
      region.dispatchEvent(new CustomEvent("sarnased:restored"));
    });

    /* The three chip sets are heard at the form and filtered by `name`
       (ENG-090). The filter used to be htmx's own —
       `change[target.name==='policy_areas'||…] from:closest form` — but a
       trigger filter is a string compiled into a function, which
       `allowEval = false` and the page's `script-src 'self'` both refuse
       (ENG-124). So the decision is made here, over the names the region
       lists in `data-similar-chips`, and the region hears one plain event;
       its `delay:250ms` still folds a burst of ticks into one request. */
    document.addEventListener("change", function (event) {
      var region = document.getElementById("sarnased-teemad");
      var target = event.target;
      if (!region || !target || !target.name) {
        return;
      }
      var form = region.closest("form");
      if (!form || !form.contains(target)) {
        return;
      }
      var names = (region.getAttribute("data-similar-chips") || "").split(/\s+/);
      if (names.indexOf(target.name) === -1) {
        return;
      }
      region.dispatchEvent(new CustomEvent("sarnased:chips"));
    });
  });

  /* ---- Composer: Ctrl/Cmd+Enter submits, Esc closes optional fields ------ */
  document.addEventListener("keydown", function (event) {
    var composer = event.target.closest ? event.target.closest("form[data-composer]") : null;
    if (!composer) {
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      composer.requestSubmit();
      return;
    }
    if (event.key === "Escape") {
      composer.querySelectorAll("[data-reveals]").forEach(function (trigger) {
        var target = document.getElementById(trigger.getAttribute("data-reveals"));
        if (target && !target.hidden) {
          target.hidden = true;
          trigger.classList.remove("is-active");
          syncRevealState(target);
        }
      });
    }
  });

  /* ---- `Loobu` on a panel swapped into a slot -----------------------------
   * The `Menetluse kulg` date panel opens into `#menetluse-kulg-muuda` from a
   * click on a rail step (`rail_step_date_form.html`). `Loobu` empties that
   * slot — nothing is posted — and puts focus back on the step that opened it.
   */
  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("[data-close-slot]") : null;
    if (!button) {
      return;
    }
    var slot = document.getElementById(button.getAttribute("data-close-slot"));
    if (!slot) {
      return;
    }
    event.preventDefault();
    var back = button.getAttribute("data-return-to");
    slot.innerHTML = "";
    /* A refusal's mark goes with the panel it was about (`data-draft-refused`). */
    slot.removeAttribute("data-draft-refused");
    slot.refusedChoices = null;
    var opener = back ? document.getElementById(back) : null;
    if (opener) {
      opener.focus();
    }
  });

  /* Esc on the date panel is its `Loobu`. */
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented || !event.target.closest) {
      return;
    }
    var panel = event.target.closest(".kulgform--one");
    var close = panel ? panel.querySelector("[data-close-slot]") : null;
    if (close) {
      event.preventDefault();
      close.click();
    }
  });

  /* A click on a rail step opens its panel in the slot `Muuda kulgu` uses. An
   * edited `Muuda kulgu` there is not replaced unasked: the person confirms
   * dropping it, or the click does nothing. */
  document.body.addEventListener("htmx:confirm", function (event) {
    var source = event.detail && event.detail.elt;
    if (!source || !source.classList || !source.classList.contains("tl-step__pick")) {
      return;
    }
    var slot = document.getElementById("menetluse-kulg-muuda");
    if (!slot || !slot.querySelector("form") || !(holdsUnsavedInput(slot) || holdsRefusedText(slot))) {
      return;
    }
    event.preventDefault();
    if (window.confirm("Menetluse kulu muudatused on salvestamata. Kas loobud neist?")) {
      event.detail.issueRequest(true);
    }
  });

  /* ---- `Loobu` inside a disclosure ---------------------------------------
   * The click equivalent of the `Esc` the handler below already answers, for
   * the one editor where leaving is the *expected* outcome rather than the
   * exception: a removal confirmation is opened far more often than it is
   * confirmed, and a reader who opened it to read what it says needs a way out
   * that is on the screen (AGENTS.md: every keyboard shortcut has an obvious
   * click equivalent — and this is the click half).
   *
   * Delegated and declarative, so a second confirmation anywhere on the
   * product gets it by writing the attribute rather than by writing script.
   */
  document.addEventListener("click", function (event) {
    if (!event.target.closest) {
      return;
    }
    var button = event.target.closest("[data-close-disclosure]");
    if (!button) {
      return;
    }
    var holder = button.closest("details");
    if (!holder) {
      return;
    }
    event.preventDefault();
    /* `Loobu` means the typing is dropped, not parked: the form goes back to
       what the server rendered, so the box opens clean next time. (Esc only
       closes the panel and keeps what was typed for the next opening.) */
    var form = button.closest("form");
    if (form && holder.contains(form)) {
      form.reset();
    }
    holder.open = false;
    var trigger = holder.querySelector("summary");
    if (trigger) {
      trigger.focus();
    }
  });

  /* ---- Inline editors: Ctrl/Cmd+Enter saves, Esc cancels -----------------
   * Every edit in the Matter workflow happens where the value is shown, in a
   * disclosure that opened in place. The two keys behave the same in all of
   * them — the summary, the position, an engagement, a `LISA TEEMALE`
   * operation — because a shortcut that works in one box and not the next is a
   * shortcut nobody trusts. Both have a visible click equivalent beside them
   * (master specification 22.3).
   *
   * **`form[data-addform]` is named beside `details form`, not instead of it.**
   * The `LISA TEEMALE` panels were `<details>` until 2026-09-14 and were reached
   * through the first selector alone; splitting the chip from the form took them
   * out of it, and `Ctrl+Enter` in `+ Märge` silently stopped saving — a
   * keystroke that does nothing looks exactly like a page that is still
   * thinking. Every other editor here is still a `<details>`.
   *
   * Delegated, so it costs nothing per editor and survives every HTMX swap.
   */
  /* The form's one submit button, when that button's own name and value say what
   * is being saved: a save without it would arrive without its answer. With
   * several, no one of them is the save, and the form is sent as before. */
  function namedSubmitOf(form, from) {
    var submits = Array.prototype.filter.call(form.elements, function (control) {
      return control.type === "submit";
    });
    var only = submits.length === 1 ? submits[0] : null;
    return only && only.name && !only.disabled && from.matches("input, select, textarea") ? only : undefined;
  }

  document.addEventListener("keydown", function (event) {
    if (!event.target.closest) {
      return;
    }
    var form = event.target.closest("details form, form[data-addform]");
    if (!form || event.target.closest("form[data-composer]")) {
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      /* Never a confirmation: `Eemalda` and `Kinnita tagasivõtmine` are
         pressed on purpose, not reached by a save chord from their `Loobu`. */
      if (form.matches(".uxtl__removeform")) {
        return;
      }
      event.preventDefault();
      form.requestSubmit(namedSubmitOf(form, event.target));
      return;
    }
    /* Escape that something inside the form has already handled — the
       organisation suggestions, a calendar — was meant for that popup, not
       for the panel around it. It used to close both, so one key hid the
       form and everything typed in it (2026-10-17 audit, JUX-007). A second
       Escape, with nothing else open, still closes the panel. */
    if (event.key !== "Escape" || event.defaultPrevented) {
      return;
    }
    var holder = form.closest("details");
    if (holder && holder.open) {
      event.preventDefault();
      holder.open = false;
      var trigger = holder.querySelector("summary");
      if (trigger) {
        trigger.focus();
      }
      return;
    }
    /* A `LISA TEEMALE` panel closes by un-choosing it, and focus goes back to
       the radio rather than to its label: the label is what is painted, the
       radio is what is focusable, and the ring is drawn on the first from the
       second. */
    var panel = form.closest("[data-addpanel]");
    var pick = panel && panel.id ? document.getElementById(panel.id + "-valik") : null;
    if (pick && pick.checked) {
      event.preventDefault();
      pick.checked = false;
      pick.focus();
    }
  });

  /* ---- Progressive disclosure --------------------------------------------
   * A "reveals" button shows an optional block. (Its sibling, the "toggles"
   * checkbox, went with the composer that used it — ENG-106.)
   */

  /* HTMX swaps whole surfaces and `htmx:afterSwap` fires for every one of them,
     so a listener attached without a guard is attached again for any element
     that survives a swap of its container — and then a single click toggles a
     disclosure twice and it looks like nothing happened. The flag is on the
     element, so it travels with it and dies with it. */
  function once(element, name) {
    var key = "bound" + name;
    if (element.dataset[key]) {
      return false;
    }
    element.dataset[key] = "1";
    return true;
  }

  /* ---- Which suggestions are in use, and what was there before them -------
   * «Kasuta» is a two-state control: pressing it puts a suggestion into the
   * form, pressing it again takes it back out. That needs two things the old
   * apply-only button did not have — a record of *which* suggestion is in use,
   * and a record of what the control held before it went in.
   *
   * **Why the state is stored rather than derived.** The button used to read
   * its own state off the control: selected if the box happened to hold the
   * suggested value. That is cheap and it is wrong in both directions. It calls
   * a value somebody typed by hand «Kasutusel», which claims a decision they
   * did not make; and after a refused save it cannot tell an accepted
   * suggestion from a coincidence, so the page comes back having forgotten what
   * was chosen. What the control holds and what the person chose are two
   * different facts and only one of them is a choice.
   *
   * **Where it lives.** On the form node, so it survives every intake fragment
   * swap — the poller replaces `#intake-panel` inside the form, never the form
   * — and dies with the document, because none of it is a stored fact about
   * anything. There is no model for «accepted suggestion» and there must not be:
   * this is a decision about an unsaved form, and once the Teema is saved the
   * fields carry the answer themselves (docs/adr/0064, amended 2026-09-12).
   *
   * A refused POST *is* a new document, which is what the hidden
   * `suggestion_state` field is for: the browser writes this store into it on
   * every change, the server hands it straight back, and the choices survive a
   * validation round trip without being written anywhere.
   */
  var SUGGESTION_STATE_FIELD = "suggestion_state";

  function suggestionStore(form) {
    if (!form.suggestionStore) {
      form.suggestionStore = restoredSuggestions(form);
    }
    return form.suggestionStore;
  }

  /* Whatever survived the round trip, and an empty store if anything at all is
     off. This is our own value coming back to us, but it arrives as text in a
     document and is read as such: a shape that is not two objects of arrays is
     discarded rather than trusted. */
  function restoredSuggestions(form) {
    var empty = { chosen: {}, baseline: {} };
    var field = form.querySelector('input[name="' + SUGGESTION_STATE_FIELD + '"]');
    if (!field || !field.value) {
      return empty;
    }
    try {
      var parsed = JSON.parse(field.value);
      if (!parsed || typeof parsed !== "object") {
        return empty;
      }
      return { chosen: plainLists(parsed.chosen), baseline: plainLists(parsed.baseline) };
    } catch (error) {
      return empty;
    }
  }

  function plainLists(value) {
    var out = {};
    if (!value || typeof value !== "object") {
      return out;
    }
    Object.keys(value).forEach(function (key) {
      if (Array.isArray(value[key])) {
        out[key] = value[key].map(String);
      }
    });
    return out;
  }

  function rememberSuggestions(form) {
    var field = form.querySelector('input[name="' + SUGGESTION_STATE_FIELD + '"]');
    if (field) {
      field.value = JSON.stringify(suggestionStore(form));
    }
  }

  function suggestionControls(form, name) {
    return Array.prototype.slice.call(
      form.querySelectorAll('[name="' + name + '"], [name="' + name + '_other"]')
    );
  }

  /* A checkbox group holds several answers at once; a text box and a radio group
     hold exactly one. That is the whole difference, and it decides both what
     «use this one instead» means and what taking one back restores. */
  function suggestionIsMulti(controls) {
    return controls.some(function (control) {
      return control.type === "checkbox";
    });
  }

  /* The field's answer as the form would submit it — the ticked values, or the
     text. Never the visible label: restoring has to put back the control's own
     value, or an organisation comes back as its name and submits as nothing. */
  function suggestionValue(controls) {
    if (suggestionIsMulti(controls)) {
      return controls
        .filter(function (control) {
          return control.checked && control.value !== "";
        })
        .map(function (control) {
          return control.value;
        });
    }
    var radios = controls.filter(function (control) {
      return control.type === "radio";
    });
    if (radios.length) {
      var picked = radios.filter(function (radio) {
        return radio.checked;
      });
      return picked.length ? [picked[0].value] : [];
    }
    var text = controls.filter(function (control) {
      return control.type !== "checkbox" && control.type !== "radio";
    })[0];
    return text ? [(text.value || "").trim()] : [];
  }

  /* Write a whole logical value back into whatever kind of control holds it,
     and answer with the control worth putting the cursor on. */
  function writeSuggestionValue(controls, values) {
    var wanted = values.filter(function (value) {
      return value !== "";
    });
    var boxes = controls.filter(function (control) {
      return control.type === "checkbox" || control.type === "radio";
    });
    if (boxes.length) {
      var landed = null;
      boxes.forEach(function (box) {
        var on = wanted.indexOf(box.value) !== -1;
        if (on) {
          landed = box;
          /* A long-tail chip sits behind a closed disclosure; open it so the
             tick is visible where it was made. */
          var details = box.closest("details");
          if (details) {
            details.open = true;
          }
        }
        if (box.checked !== on) {
          box.checked = on;
          box.dispatchEvent(new Event("change", { bubbles: true }));
        }
      });
      return landed;
    }
    var text = controls.filter(function (control) {
      return control.type !== "checkbox" && control.type !== "radio";
    })[0];
    if (!text) {
      return null;
    }
    text.value = wanted[0] || "";
    text.dispatchEvent(new Event("input", { bubbles: true }));
    text.dispatchEvent(new Event("change", { bubbles: true }));
    return text;
  }

  /* Tick one box without disturbing the field's other answers. A `Valdkond` or
     a `Kellelt` holds several at once, so choosing one suggestion there is an
     addition and never a replacement. */
  function suggestionTick(controls, value) {
    var landed = null;
    controls.forEach(function (box) {
      if (box.value !== value) {
        return;
      }
      landed = box;
      if (!box.checked) {
        box.checked = true;
        box.dispatchEvent(new Event("change", { bubbles: true }));
      }
      var details = box.closest("details");
      if (details) {
        details.open = true;
      }
    });
    return landed;
  }

  /* Record that `values` are now in use for this field, capturing what the
     person had first. Called by «Kasuta» and by the reader's own autofill, so
     that a control the browser filled reads as chosen for the same reason a
     clicked one does — because something put it there and the page knows what.

     **The baseline is captured once per sequence.** Suggestion A, then B, then B
     off must return to what the person had before A — not to A, which is a
     machine value they never chose. So the capture happens only when nothing is
     in use for the field yet. */
  function suggestionAdopt(form, name, values, replace) {
    var store = suggestionStore(form);
    var held = store.chosen[name] || [];
    if (!held.length) {
      store.baseline[name] = suggestionValue(suggestionControls(form, name));
    }
    if (replace) {
      /* The reader replacing its own earlier answer. One poll's proposal is not
         added to the previous poll's — it supersedes it — and the baseline
         underneath both of them is still the person's. */
      store.chosen[name] = values.slice();
    } else if (suggestionIsMulti(suggestionControls(form, name))) {
      store.chosen[name] = held.concat(
        values.filter(function (value) {
          return held.indexOf(value) === -1;
        })
      );
    } else {
      /* One answer, one active suggestion. Choosing B where A was active
         replaces it rather than adding to it, because the control it writes
         into can only hold one of them. */
      store.chosen[name] = values.slice(0, 1);
    }
    rememberSuggestions(form);
    syncSuggestionButtons(form, name);
  }

  /* Take one suggestion back out, and put the field back the way it was. */
  function suggestionWithdraw(form, name, value) {
    var store = suggestionStore(form);
    var controls = suggestionControls(form, name);
    var baseline = store.baseline[name] || [];
    var held = (store.chosen[name] || []).filter(function (each) {
      return each !== value;
    });
    if (suggestionIsMulti(controls)) {
      /* Only this one's box, and only if the person did not already have it
         ticked: withdrawing a suggestion must not remove an answer that was
         theirs before it arrived. */
      if (baseline.indexOf(value) === -1) {
        controls.forEach(function (box) {
          if (box.value === value && box.checked) {
            box.checked = false;
            box.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
      }
    } else {
      writeSuggestionValue(controls, baseline);
    }
    if (held.length) {
      store.chosen[name] = held;
    } else {
      delete store.chosen[name];
      delete store.baseline[name];
    }
    rememberSuggestions(form);
    syncSuggestionButtons(form, name);
  }

  /* The person now owns this field. Their value stays exactly as it is — this
     only stops the page claiming a suggestion is in use, and drops the baseline
     with it, because what was there before a suggestion they have since typed
     over is no longer anything to return to. */
  function suggestionRelease(form, name) {
    var store = suggestionStore(form);
    if (!store.chosen[name] && !store.baseline[name]) {
      return;
    }
    delete store.chosen[name];
    delete store.baseline[name];
    rememberSuggestions(form);
    syncSuggestionButtons(form, name);
  }

  function suggestionIsChosen(form, name, value) {
    return (suggestionStore(form).chosen[name] || []).indexOf(value) !== -1;
  }

  function syncSuggestionButtons(form, name) {
    form.querySelectorAll('[data-suggest-for="' + name + '"]').forEach(function (button) {
      var on = suggestionIsChosen(form, name, button.getAttribute("data-suggest-value") || "");
      button.classList.toggle("is-selected", on);
      button.setAttribute("aria-pressed", on ? "true" : "false");
      /* The state in words as well as in colour. A screen reader has
         `aria-pressed`; everybody else has a button that stops saying «use
         this» once it has been used (task §1.6). */
      button.textContent = on ? "Kasutusel" : "Kasuta";
    });
  }

  /* Every button that reveals `target` — Dokumendid has two «↑ Lae üles» and
     two «SharePointi viide» — and the composer's Escape that hides them all. */
  function syncRevealState(target) {
    document.querySelectorAll('button[data-reveals="' + target.id + '"]').forEach(function (button) {
      button.setAttribute("aria-expanded", target.hidden ? "false" : "true");
      button.classList.toggle("is-active", !target.hidden);
    });
  }

  /* «pp.kk.aaaa» is a placeholder, so it is gone at the first digit typed and
     a screen reader may never say it. One shared, visually hidden sentence
     describes every date box instead, appended to whatever description the
     box already has — a refusal's included (WCAG 3.3.2, A11Y-03). */
  var DATE_FORMAT_ID = "kuupaeva-vorming";
  function describeDateFormat(scope) {
    var boxes = scope.querySelectorAll('input.dateinput[placeholder="pp.kk.aaaa"]');
    if (!boxes.length) {
      return;
    }
    if (!document.getElementById(DATE_FORMAT_ID)) {
      var hint = document.createElement("span");
      hint.id = DATE_FORMAT_ID;
      hint.textContent = "Kuupäev kujul pp.kk.aaaa";
      /* `hidden`, not visually hidden (A-20): a description is read from its
         `aria-describedby` target even when that target is hidden, so every
         date box still says the format, while the sentence itself is no
         longer loose page content outside every landmark, nor read a second
         time at the end of the page. It also adds nothing to the layout. */
      hint.hidden = true;
      document.body.appendChild(hint);
    }
    boxes.forEach(function (box) {
      var ids = (box.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
      if (ids.indexOf(DATE_FORMAT_ID) === -1) {
        ids.push(DATE_FORMAT_ID);
        box.setAttribute("aria-describedby", ids.join(" "));
      }
    });
  }

  function bind(root) {
    var scope = root || document;

    describeDateFormat(scope);

    scope.querySelectorAll("[data-reveals]").forEach(function (trigger) {
      if (!once(trigger, "Reveal")) {
        return;
      }
      /* A panel the server rendered open — a refused closure comes back that
         way — must find its chip already active, or the first click on it
         would close the section holding the error. */
      var revealed = document.getElementById(trigger.getAttribute("data-reveals"));
      trigger.classList.toggle("is-active", !!revealed && !revealed.hidden);
      /* A button that opens a panel says so to a screen reader too, not only
         in colour (WCAG 4.1.2, A11Y-08). Buttons only: Õigusakt's chips carry
         the same hook on a checkbox label, whose state is the checkbox's. */
      var isButton = trigger.tagName === "BUTTON";
      if (isButton && revealed) {
        trigger.setAttribute("aria-controls", revealed.id);
        trigger.setAttribute("aria-expanded", revealed.hidden ? "false" : "true");
      }
      trigger.addEventListener("click", function () {
        var target = document.getElementById(trigger.getAttribute("data-reveals"));
        if (!target) {
          return;
        }
        target.hidden = !target.hidden;
        trigger.classList.toggle("is-active", !target.hidden);
        syncRevealState(target);
        if (!target.hidden) {
          var first = target.querySelector("input, select, textarea");
          if (first) {
            first.focus();
          }
        }
      });
    });

    /* A filter commits a *chosen* value, never a value passed through
       (ENG-035). `data-autosubmit` is on read-only filters only — Dokumendid'
       Roll and Aasta, the two review queues — and never on a business write,
       whose decision is its own Salvesta.

       On Chromium/Windows a closed select fires `change` for every ArrowDown,
       ArrowUp and type-ahead letter, so committing on `change` alone reloaded
       the page at each keystroke and a keyboard user could never reach the
       option they wanted. A pointer choice still commits at once; a keyboard
       walk commits on Enter, or when the person leaves the control holding a
       value other than the one it last committed. The visible submit button
       stays for everybody, and for anybody without scripting. */
    scope.querySelectorAll("[data-autosubmit]").forEach(function (control) {
      if (!once(control, "Autosubmit")) {
        return;
      }
      var committed = control.value;
      var byKeyboard = false;
      var commit = function () {
        if (!control.form || control.value === committed) {
          return;
        }
        committed = control.value;
        control.form.requestSubmit();
      };
      control.addEventListener("pointerdown", function () {
        byKeyboard = false;
      });
      control.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          byKeyboard = false;
          if (control.value !== committed) {
            event.preventDefault();
            commit();
          }
          return;
        }
        if (event.key !== "Tab" && event.key !== "Shift") {
          byKeyboard = true;
        }
      });
      control.addEventListener("change", function () {
        if (!byKeyboard) {
          commit();
        }
      });
      control.addEventListener("blur", function () {
        if (byKeyboard) {
          byKeyboard = false;
          commit();
        }
      });
    });

    /* The private note saves itself and says so. What it last saved is kept
       per box, and only a save the server confirmed moves it
       (`Workspace failures` near the top of this file, ENG-012). */
    scope.querySelectorAll("form[data-autosave]").forEach(function (form) {
      if (!once(form, "Autosave")) {
        return;
      }
      var box = form.querySelector("textarea");
      if (box && !autosaved.has(box)) {
        autosaved.set(box, box.value);
      }
    });
  }

  /* ---- The Arvamused section keeps the register's state ------------------
   * Teemad carries two independent searches: `?q=` narrows teemad and
   * `?arvamus_q=` narrows the Arvamused section under them (docs/adr/0047).
   * Both live in one address, and neither may reset the other.
   *
   * The register's live search swaps `#teemad-tulemused` and pushes a new
   * address. The Arvamused section sits *outside* that region, so everything
   * the server baked into it — the tab hrefs, and the hidden inputs the opinion
   * form carries the register's state in — still describes the address the page
   * was *rendered* with. Two things then go wrong, and the second is the worse
   * one:
   *
   *   - following a stale tab href navigates to the old `?q=` and silently
   *     undoes the teemad search somebody just typed;
   *   - a stale hidden `q` is sent with the opinion search, and the server
   *     composes `HX-Push-Url` from it — writing the old register state over
   *     the correct address bar, which is worse than not pushing at all.
   *
   * So the section is resynced from what is actually true — `location.search`
   * for the register's state — whenever htmx pushes a new address, and again at
   * click time for a tab, which also folds in whatever is in the opinion box
   * right now.
   *
   * Nothing here is the only way to do anything. With JavaScript off there is
   * no live search for anything to go stale from, so the server-rendered markup
   * is already right and none of this runs.
   */
  var OPINION_PARAMS = ["arvamus_q", "arvamus_vaade"];

  function opinionForm() {
    var box = document.getElementById("arvamused-otsing");
    return box ? box.form : null;
  }

  /* The register's half of the current address, as name/value pairs. */
  function registerState() {
    var pairs = [];
    new URL(window.location.href).searchParams.forEach(function (value, name) {
      if (OPINION_PARAMS.indexOf(name) === -1 && value) {
        pairs.push([name, value]);
      }
    });
    return pairs;
  }

  /* Rewrite the opinion form's carried register inputs to match the address.
   *
   * The opinion form's own controls are left alone: `arvamus_q` is what
   * somebody is typing into and `arvamus_vaade` is which tab they are on, and
   * neither is the register's to set.
   */
  function syncOpinionForm() {
    var form = opinionForm();
    if (!form) {
      return;
    }
    form.querySelectorAll("input[type=hidden][data-register-state]").forEach(function (input) {
      input.remove();
    });
    registerState().forEach(function (pair) {
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = pair[0];
      input.value = pair[1];
      input.setAttribute("data-register-state", "");
      form.appendChild(input);
    });
  }

  document.addEventListener("htmx:pushedIntoHistory", syncOpinionForm);

  document.addEventListener("click", function (event) {
    var tab = event.target.closest ? event.target.closest("[data-opinion-tab]") : null;
    if (!tab || event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey) {
      return;
    }
    var address = new URL(window.location.href);
    address.hash = "arvamused";
    address.searchParams.set("arvamus_vaade", tab.getAttribute("data-opinion-tab"));

    var box = document.getElementById("arvamused-otsing");
    if (box && box.value) {
      address.searchParams.set("arvamus_q", box.value);
    } else if (box) {
      address.searchParams.delete("arvamus_q");
    }
    tab.setAttribute("href", address.pathname + address.search + "#arvamused");
  });

  /* ---- Menus close the way people expect --------------------------------
   * A <details> menu stays open until its own summary is clicked again, which
   * is right for a disclosure inside a page and wrong for one that floats over
   * it. Delegated, so it costs nothing per menu and survives every swap.
   */
  document.addEventListener("click", function (event) {
    document.querySelectorAll("details.headmenu[open]").forEach(function (menu) {
      if (!menu.contains(event.target)) {
        menu.open = false;
      }
    });
  });

  /* Escape closes the disclosure the focus is in — and the floating menus
     from anywhere — and puts the focus on its trigger.

     The inline editors' handler above answers Escape only from inside their
     form, so a disclosure opened with Enter, the focus still on its
     `<summary>`, stayed open: the header's inline editors, its ⋯ menu (missing
     here although the click-outside above closes it) and `Täpsem otsing`,
     which had no handler at all (2026-10-23 bug-bounty, B-05).

     Only the innermost open `<details>` around the focus, and only when it is
     one of these: Escape inside something else open in them — a calendar, a
     nested editor — belongs to that, and a key something closer already
     handled is left alone (JUX-007). */
  var ESCAPABLE = "details.headmenu, details.inlineedit, details.filterpanel, details.rowmenu";

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented) {
      return;
    }
    var inner = event.target.closest ? event.target.closest("details[open]") : null;
    /* Minu asjad's ⋯ row menu holds two folds of its own — «Nihuta kuupäeva»
       and «Lisa meeldetuletus» — and Escape from inside either closes the menu
       they belong to, as it does from any other item (A11Y-05). A calendar
       open in one of them has already taken the key (`defaultPrevented`). */
    if (inner && !inner.matches(ESCAPABLE) && inner.parentElement) {
      inner = inner.parentElement.closest("details.rowmenu[open]") || inner;
    }
    var open = inner && inner.matches(ESCAPABLE)
      ? inner
      : document.querySelector("details.headmenu[open]");
    if (open) {
      event.preventDefault();
      open.open = false;
      var trigger = open.querySelector("summary");
      if (trigger) {
        trigger.focus();
      }
    }
  });

  /* ---- The period control: show only the fields the precision needs -------
   * Progressive enhancement only. With scripting off every group is visible,
   * every one is optional, and the server decides which of them it needs — so
   * the form still works and still refuses an impossible combination
   * (app/intelligence/forms.py, Stage-2G brief 7, 49).
   */
  function bindPeriodFields(scope) {
    if (!scope || !scope.querySelectorAll) {
      return;
    }
    /* Every precision control on the page, not one addressed by id. The
     * composer carries two of them at once — the next step's date and an
     * important deadline's — so the pairing is structural: a `.periodfields`
     * block belongs to the `.choiceset` that precedes it under the same
     * parent. */
    scope.querySelectorAll(".periodfields").forEach(function (fields) {
      /* The *nearest preceding* `.choiceset`, walked backwards. Jõustumine has
         two of them in one parent — "what is known about the date" comes
         before "how exact is it" — and taking the first match paired the
         period groups with the wrong question, which hid the date field
         entirely and made the form unusable. */
      var chooser = fields.previousElementSibling;
      while (chooser && !chooser.classList.contains("choiceset")) {
        chooser = chooser.previousElementSibling;
      }
      if (chooser) {
        bindOnePeriodControl(scope, fields, chooser);
      }
    });
  }

  function bindOnePeriodControl(scope, fields, chooser) {
    /* Jõustumine asks a question before the precision one: a commencement that
     * happens "üldises korras" has no date to be precise about, so the whole
     * control goes away rather than sitting there inviting a fabricated day.
     *
     * Looked for inside this control's own form rather than anywhere in the
     * scope. The Jõustumine form opens inline on the Matter page now, a few
     * hundred pixels below a composer carrying a period control of its own —
     * and a scope-wide lookup would hand the commencement form's kind radios
     * the power to hide the composer's «Oluline tähtaeg» fields. */
    var owner = (fields.closest && fields.closest("form")) || scope;
    var kindChooser = owner.querySelector("#joustumise-liik");
    var groups = Array.prototype.slice.call(
      fields.querySelectorAll(".periodfields__group")
    );
    var sync = function () {
      var chosen = chooser.querySelector("input:checked");
      var value = chosen ? chosen.value : "";
      if (kindChooser) {
        var kind = kindChooser.querySelector("input:checked");
        var dated = kind ? kind.value === "KNOWN_DATE" : true;
        chooser.hidden = !dated;
        chooser.classList.toggle("is-hidden", !dated);
        fields.hidden = !dated;
        fields.classList.toggle("is-hidden", !dated);
        if (!dated) {
          return;
        }
      }
      groups.forEach(function (group) {
        var applicable = (group.getAttribute("data-precision") || "").split(" ");
        /* `hidden` alone loses to any component rule that sets `display`, which
         * is how the composer's disclosure was broken once already — so the
         * class carries the rule and `hidden` carries the semantics. */
        var show = value !== "" && applicable.indexOf(value) !== -1;
        group.hidden = !show;
        group.classList.toggle("is-hidden", !show);
      });
    };
    chooser.querySelectorAll("input[type=radio]").forEach(function (radio) {
      if (once(radio, "Precision")) {
        radio.addEventListener("change", sync);
      }
    });
    if (kindChooser) {
      kindChooser.querySelectorAll("input[type=radio]").forEach(function (radio) {
        if (once(radio, "Kind")) {
          radio.addEventListener("change", sync);
        }
      });
    }
    sync();
  }

  /* ---- The Estonian date control ----------------------------------------
   * Every date box in the application is a text input reading 7.9.2026,
   * because a native date input renders in the *browser's* locale: a lawyer on
   * a US-English Windows saw mm/dd/yyyy on an otherwise Estonian form, with no
   * way to know it would read 7.9.2026 as the 9th of July (app/core/dates.py).
   *
   * This adds back the calendar that control gave up. Weeks start on Monday,
   * the headings and month names are Estonian, and it is progressive
   * enhancement throughout: with scripting off the box is still a text field
   * the server parses, which is what a keyboard user was typing into anyway.
   */
  var WEEKDAYS = ["E", "T", "K", "N", "R", "L", "P"];
  var WEEKDAY_NAMES = [
    "esmaspäev",
    "teisipäev",
    "kolmapäev",
    "neljapäev",
    "reede",
    "laupäev",
    "pühapäev",
  ];
  var MONTHS = [
    "jaanuar", "veebruar", "märts", "aprill", "mai", "juuni",
    "juuli", "august", "september", "oktoober", "november", "detsember",
  ];

  function formatEstonian(date) {
    return date.getDate() + "." + (date.getMonth() + 1) + "." + date.getFullYear();
  }

  /* Mirrors app/core/dates.parse_estonian_date, including its refusal to
     approximate: 31.02 is somebody mistyping, and the 28th is not what they
     meant. ISO is accepted for the same reason the server accepts it — links
     written before this control carry it. */
  function parseEstonian(text) {
    var value = (text || "").trim();
    var parts = /^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$/.exec(value);
    var year, month, day;
    if (parts) {
      day = parseInt(parts[1], 10);
      month = parseInt(parts[2], 10);
      year = parseInt(parts[3], 10);
      if (parts[3].length === 2) {
        year += 2000;
      }
    } else {
      var iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
      if (!iso) {
        return null;
      }
      year = parseInt(iso[1], 10);
      month = parseInt(iso[2], 10);
      day = parseInt(iso[3], 10);
    }
    var candidate = new Date(year, month - 1, day);
    if (
      candidate.getFullYear() !== year ||
      candidate.getMonth() !== month - 1 ||
      candidate.getDate() !== day
    ) {
      return null;
    }
    return candidate;
  }

  function sameDay(a, b) {
    return (
      a.getFullYear() === b.getFullYear() &&
      a.getMonth() === b.getMonth() &&
      a.getDate() === b.getDate()
    );
  }

  /* Monday is 0 here. getDay() calls Sunday 0, which is the American week and
     would put every date in the grid one column out. */
  function mondayIndex(date) {
    return (date.getDay() + 6) % 7;
  }

  function closePicker(panel) {
    panel.hidden = true;
    var trigger = panel.parentNode
      ? panel.parentNode.querySelector(".datepicker__trigger")
      : null;
    if (trigger) {
      trigger.setAttribute("aria-expanded", "false");
    }
  }

  function daysInMonth(year, month) {
    return new Date(year, month + 1, 0).getDate();
  }

  /* The same day `months` away, or the last day of that month when it is
     shorter: PageDown from 31 January is 28 February, not 3 March. */
  function addMonths(date, months) {
    var first = new Date(date.getFullYear(), date.getMonth() + months, 1);
    var last = daysInMonth(first.getFullYear(), first.getMonth());
    return new Date(first.getFullYear(), first.getMonth(), Math.min(date.getDate(), last));
  }

  function addDays(date, days) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days);
  }

  var calendarCount = 0;

  /* ---- The calendar as a dialog with a day grid (2026-10-17 audit, JUX-008)
   * The panel is a labelled `role="dialog"`; the month is a `role="grid"`
   * named by its title, in week rows with the weekday names as column headers.
   * The days are **one Tab stop**: only the active day has `tabindex="0"`, and
   * the arrow keys move it — Left/Right a day, Up/Down a week, Home/End to the
   * week's Monday and Sunday, PageUp/PageDown a month (with Shift, a year).
   * Moving past the month's edge redraws that month and keeps going. Enter or
   * Space on a day is the button's own click, so choosing is unchanged.
   *
   * The rows are `display: contents`, so the seven-column CSS grid and every
   * measurement in e2e/test_datepicker_target_size.py stay as they were. */
  function buildCalendar(panel, input, visible, active) {
    panel.textContent = "";
    if (!panel.dataset.calendarId) {
      calendarCount += 1;
      panel.dataset.calendarId = "kalender-" + calendarCount;
    }
    var titleId = panel.dataset.calendarId + "-kuu";

    var head = document.createElement("div");
    head.className = "datepicker__head";

    var previous = document.createElement("button");
    previous.type = "button";
    previous.className = "datepicker__nav";
    previous.textContent = "‹";
    previous.setAttribute("aria-label", "Eelmine kuu");
    previous.setAttribute("data-datepicker-nav", "previous");

    var title = document.createElement("span");
    title.className = "datepicker__title";
    title.id = titleId;
    title.setAttribute("aria-live", "polite");
    title.textContent = MONTHS[visible.getMonth()] + " " + visible.getFullYear();

    var next = document.createElement("button");
    next.type = "button";
    next.className = "datepicker__nav";
    next.textContent = "›";
    next.setAttribute("aria-label", "Järgmine kuu");
    next.setAttribute("data-datepicker-nav", "next");

    /* `stopPropagation`, and it is load-bearing rather than defensive.
     *
     * `buildCalendar` starts by emptying the panel, which detaches the very
     * button that was clicked. The click then carries on to the document, where
     * the outside-close check asks whether the wrapper contains `event.target`
     * — and a detached node is contained by nothing, so the answer was false
     * and the panel closed the instant it had been rebuilt. Somebody clicking
     * "next month" saw the calendar vanish.
     *
     * Keeping the event inside the calendar is the honest fix: navigating a
     * month is not a click outside the calendar and should never have been
     * offered to a listener whose job is to notice one. The document listener
     * is hardened separately, so neither depends on the other.
     *
     * **Focus goes back to the arrow that was pressed.** The rebuild detaches
     * it, and focus on a detached node falls to `<body>` — a keyboard user who
     * pressed «Järgmine kuu» was thrown out of the calendar (JUX-008). The new
     * arrow of the same direction takes it. */
    var navigate = function (direction, months) {
      return function (event) {
        event.stopPropagation();
        buildCalendar(
          panel,
          input,
          new Date(visible.getFullYear(), visible.getMonth() + months, 1)
        );
        var again = panel.querySelector('[data-datepicker-nav="' + direction + '"]');
        if (again) {
          again.focus();
        }
      };
    };
    previous.addEventListener("click", navigate("previous", -1));
    next.addEventListener("click", navigate("next", 1));

    head.appendChild(previous);
    head.appendChild(title);
    head.appendChild(next);
    panel.appendChild(head);

    var grid = document.createElement("div");
    grid.className = "datepicker__grid";
    grid.setAttribute("role", "grid");
    grid.setAttribute("aria-labelledby", titleId);

    var newRow = function () {
      var row = document.createElement("div");
      row.className = "datepicker__row";
      row.setAttribute("role", "row");
      grid.appendChild(row);
      return row;
    };

    var headings = newRow();
    WEEKDAYS.forEach(function (short, index) {
      var heading = document.createElement("span");
      heading.className = "datepicker__weekday";
      heading.setAttribute("role", "columnheader");
      /* The single letter is what fits a seven-column grid; the full weekday is
         what a screen reader should say. Both, rather than one chosen for
         everybody. */
      heading.setAttribute("aria-label", WEEKDAY_NAMES[index]);
      heading.title = WEEKDAY_NAMES[index];
      heading.textContent = short;
      headings.appendChild(heading);
    });

    var first = new Date(visible.getFullYear(), visible.getMonth(), 1);
    var lead = mondayIndex(first);
    var days = daysInMonth(visible.getFullYear(), visible.getMonth());
    var selected = parseEstonian(input.value);
    var today = tallinnDate();
    var inMonth = function (date) {
      return Boolean(
        date &&
          date.getFullYear() === visible.getFullYear() &&
          date.getMonth() === visible.getMonth()
      );
    };
    /* The one day in the Tab order: the one being moved to, else the chosen
       one, else today, else the 1st. */
    var current = first;
    if (inMonth(active)) {
      current = active;
    } else if (inMonth(selected)) {
      current = selected;
    } else if (inMonth(today)) {
      current = today;
    }
    /* One informational day the calendar points at — `Tagasisidet ootame kuni`
       shows the Matter's `Arvamuse tähtaeg` this way. It is never chosen for
       the person and never limits what they may choose: the marked day is an
       ordinary button that only also says what it is, on hover (`title`) and
       to a screen reader (its name). */
    var mark = parseEstonian(input.getAttribute("data-datepicker-mark") || "");
    var markLabel = input.getAttribute("data-datepicker-mark-label") || "";

    var week = newRow();
    for (var blank = 0; blank < lead; blank += 1) {
      var filler = document.createElement("span");
      filler.className = "datepicker__blank";
      filler.setAttribute("role", "gridcell");
      week.appendChild(filler);
    }

    var choose = function (chosen) {
      return function () {
        input.value = formatEstonian(chosen);
        /* Both events, and in this order. `input` is what a live filter
           listens for; `change` is what data-autosubmit commits on. A control
           that set .value silently would look like it worked and save
           nothing. */
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
        closePicker(panel);
        input.focus();
      };
    };

    for (var day = 1; day <= days; day += 1) {
      var date = new Date(visible.getFullYear(), visible.getMonth(), day);
      if (day > 1 && mondayIndex(date) === 0) {
        week = newRow();
      }
      var cell = document.createElement("span");
      cell.className = "datepicker__cell";
      cell.setAttribute("role", "gridcell");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "datepicker__day";
      button.textContent = String(day);
      button.setAttribute("data-datepicker-day", String(day));
      button.setAttribute("aria-label", formatEstonian(date));
      button.tabIndex = sameDay(date, current) ? 0 : -1;
      if (sameDay(date, today)) {
        button.classList.add("is-today");
      }
      if (selected && sameDay(date, selected)) {
        button.classList.add("is-selected");
        button.setAttribute("aria-current", "date");
        cell.setAttribute("aria-selected", "true");
      }
      if (mark && markLabel && sameDay(date, mark)) {
        button.classList.add("is-marked");
        button.title = markLabel;
        button.setAttribute("aria-label", formatEstonian(date) + ", " + markLabel);
      }
      button.addEventListener("click", choose(date));
      cell.appendChild(button);
      week.appendChild(cell);
    }

    grid.addEventListener("keydown", function (event) {
      var from = event.target && event.target.getAttribute
        ? event.target.getAttribute("data-datepicker-day")
        : null;
      if (!from) {
        return;
      }
      var on = new Date(visible.getFullYear(), visible.getMonth(), parseInt(from, 10));
      var to = null;
      switch (event.key) {
        case "ArrowLeft":
          to = addDays(on, -1);
          break;
        case "ArrowRight":
          to = addDays(on, 1);
          break;
        case "ArrowUp":
          to = addDays(on, -7);
          break;
        case "ArrowDown":
          to = addDays(on, 7);
          break;
        case "Home":
          to = addDays(on, -mondayIndex(on));
          break;
        case "End":
          to = addDays(on, 6 - mondayIndex(on));
          break;
        case "PageUp":
          to = addMonths(on, event.shiftKey ? -12 : -1);
          break;
        case "PageDown":
          to = addMonths(on, event.shiftKey ? 12 : 1);
          break;
        default:
          return;
      }
      event.preventDefault();
      focusDay(panel, input, visible, to);
    });

    panel.appendChild(grid);

    /* The marked day may be in another month than the one shown, so the panel
       also says it in words under the grid: the person sees where the deadline
       is before navigating to it. */
    if (mark && markLabel) {
      var legend = document.createElement("p");
      legend.className = "datepicker__legend";
      var swatch = document.createElement("span");
      swatch.className = "datepicker__legend-mark";
      swatch.setAttribute("aria-hidden", "true");
      legend.appendChild(swatch);
      legend.appendChild(document.createTextNode(markLabel + " " + formatEstonian(mark)));
      panel.appendChild(legend);
    }
    /* A month with a longer name or a legend is a slightly different box. */
    placePanel(panel);
  }

  /* ---- The calendar stays inside the window (2026-10-23 bounty, B-01) ----
   * The stylesheet can anchor the panel to one side of its date box only:
   * `left: 0`, or `right: 0` under 40rem. Which side is right depends on where
   * the box sits, not on the window's width — a narrow box at the left of a
   * phone (`Millal?`, `Muuda teemat`, the header's dates) pushed a right-
   * anchored panel up to 98px off the left edge, hiding «Eelmine kuu» and the
   * Monday and Tuesday columns, and the register's «Kuni» at 768px ran a
   * left-anchored one off the right edge and scrolled the whole page sideways.
   *
   * So the open panel is measured and shifted back inside the window with an
   * 8px margin, the same margin the floating menus keep (ux.js `place`). A
   * `transform`, not `left`: it moves the box without changing the width the
   * stylesheet gave it, and the CSS anchor stays the starting point, so a panel
   * that already fits does not move at all. Measured from scratch each time —
   * on opening, on a redrawn month and on a resize while open. */
  function placePanel(panel) {
    if (panel.hidden) {
      return;
    }
    var margin = 8;
    panel.style.transform = "";
    var rect = panel.getBoundingClientRect();
    var viewport = document.documentElement.clientWidth;
    var shift = 0;
    if (rect.right > viewport - margin) {
      shift = viewport - margin - rect.right;
    }
    if (rect.left + shift < margin) {
      shift = margin - rect.left;
    }
    if (shift) {
      panel.style.transform = "translateX(" + Math.round(shift) + "px)";
    }
  }

  window.addEventListener("resize", function () {
    document.querySelectorAll(".datepicker__panel").forEach(placePanel);
  });

  /* ---- A header editor opens inside the window (2026-10-23 bounty, V-03) --
   * Above 720px a Teema header editor hangs from its own fact (static/css/
   * app.css `.inlineedit__form`, `left: 0`), and a fact near the end of the
   * meta line ran its editor off the right edge: «Arvamuse tähtaeg» ended at
   * 844–889px in a 768px window, its 📅 off-screen, and a long header did the
   * same at 1024px. Where the line wraps (≤720px) the whole line is already
   * the anchor and nothing moves. Which fact sits near the edge depends on the
   * header's words, not on the width, so — as for the calendar above — the
   * open form is measured and shifted back inside with the same 8px margin,
   * by `transform`, so an editor that already fits does not move at all. Its
   * calendar is re-placed after it. `Hetkeseis` places itself (`data-uxfloat`).
   *
   * `toggle` does not bubble, hence the capture; it also fires for an editor
   * drawn open (a refused save comes back open, E-04). */
  var HEADER_EDITOR = ".metaline details.inlineedit";

  function placeHeaderEditor(details) {
    var form = details.querySelector("form.inlineedit__form:not([data-uxfloat])");
    if (!form) {
      return;
    }
    form.style.transform = "";
    if (!details.open) {
      return;
    }
    var margin = 8;
    var rect = form.getBoundingClientRect();
    var viewport = document.documentElement.clientWidth;
    var shift = 0;
    if (rect.right > viewport - margin) {
      shift = viewport - margin - rect.right;
    }
    if (rect.left + shift < margin) {
      shift = margin - rect.left;
    }
    if (shift) {
      form.style.transform = "translateX(" + Math.round(shift) + "px)";
    }
    form.querySelectorAll(".datepicker__panel").forEach(placePanel);
  }

  document.addEventListener(
    "toggle",
    function (event) {
      var details = event.target;
      if (details && details.matches && details.matches(HEADER_EDITOR)) {
        placeHeaderEditor(details);
        if (details.open) {
          closeOtherHeaderEditors(details);
        }
      }
    },
    true
  );

  /* One header editor open at a time, and a click anywhere else closes it
     (UI test 22.12.2026, P4-016: up to four lay on top of each other). What
     was typed stays in the closed form, as after Escape; `Tühista` drops it.
     The path the event took, not `contains`: a calendar redraws the day that
     was pressed, and a detached node is inside nothing. */
  function closeOtherHeaderEditors(keep) {
    document.querySelectorAll(HEADER_EDITOR + "[open]").forEach(function (other) {
      if (other !== keep) {
        other.open = false;
      }
    });
  }

  document.addEventListener("click", function (event) {
    var path = event.composedPath ? event.composedPath() : [];
    document.querySelectorAll(HEADER_EDITOR + "[open]").forEach(function (details) {
      if (path.indexOf(details) === -1 && !details.contains(event.target)) {
        details.open = false;
      }
    });
  });

  window.addEventListener("resize", function () {
    document.querySelectorAll(HEADER_EDITOR + "[open]").forEach(placeHeaderEditor);
  });

  /* Move the grid's one Tab stop to `date` and focus it, redrawing the month
     first when the date is in another one. */
  function focusDay(panel, input, visible, date) {
    if (
      date.getFullYear() !== visible.getFullYear() ||
      date.getMonth() !== visible.getMonth()
    ) {
      buildCalendar(panel, input, new Date(date.getFullYear(), date.getMonth(), 1), date);
    } else {
      panel.querySelectorAll(".datepicker__day").forEach(function (day) {
        day.tabIndex = -1;
      });
    }
    var target = panel.querySelector(
      '.datepicker__day[data-datepicker-day="' + date.getDate() + '"]'
    );
    if (target) {
      target.tabIndex = 0;
      target.focus();
    }
  }

  /* The day that holds the Tab stop, focused — on opening the calendar. */
  function focusActiveDay(panel) {
    var active = panel.querySelector('.datepicker__day[tabindex="0"]');
    if (active) {
      active.focus();
    }
  }

  /* ---- The trigger outside the label (JUX-008) ---------------------------
   * The date box is wrapped where it stands, and where it stands is usually
   * inside its `<label>` — so the 📅 button ended up in the label too. A
   * label's content is the box's accessible name, which made every date field
   * «Millal? (kohustuslik) Ava kalender», and a label holding a second
   * labelable element is not valid HTML.
   *
   * So a label that wraps a date box becomes a `<span>` with the same classes
   * and attributes — the layout is the classes', not the tag's — and the
   * label's text becomes a `<label for>` naming the box. When that text is one
   * element (the usual `<span class="cx-f__lab">`), that element itself turns
   * into the label, so the box model is unchanged. Without scripting nothing
   * happens and the server's label stands. */
  function liftOutOfLabel(input) {
    var label = input.parentNode ? input.parentNode.closest("label") : null;
    if (!label || !input.id || label.querySelectorAll("input:not([type=hidden]), select, textarea").length > 1) {
      return;
    }
    var holderChild = input;
    while (holderChild.parentNode !== label) {
      holderChild = holderChild.parentNode;
    }
    var head = [];
    for (var node = label.firstChild; node && node !== holderChild; node = node.nextSibling) {
      if (node.nodeType !== Node.TEXT_NODE || node.textContent.trim()) {
        head.push(node);
      }
    }
    if (!head.length) {
      return;
    }

    var holder = document.createElement("span");
    Array.prototype.forEach.call(label.attributes, function (attribute) {
      if (attribute.name !== "for") {
        holder.setAttribute(attribute.name, attribute.value);
      }
    });

    var name;
    if (head.length === 1 && head[0].nodeType === Node.ELEMENT_NODE) {
      name = document.createElement("label");
      Array.prototype.forEach.call(head[0].attributes, function (attribute) {
        name.setAttribute(attribute.name, attribute.value);
      });
      while (head[0].firstChild) {
        name.appendChild(head[0].firstChild);
      }
      label.replaceChild(name, head[0]);
    } else {
      name = document.createElement("label");
      label.insertBefore(name, head[0]);
      head.forEach(function (part) {
        name.appendChild(part);
      });
    }
    name.htmlFor = input.id;

    while (label.firstChild) {
      holder.appendChild(label.firstChild);
    }
    label.parentNode.replaceChild(holder, label);
  }

  /* ---- An implausibly old date says so, and saves anyway ----------------
   * A `Märge` dated `01.01.1900` saved without comment and rendered as
   * `Märge: … 1.1.1900`. Future dates *are* refused and malformed ones are
   * refused cleanly, so the silence on the other end was inconsistent — and a
   * slipped digit (`2026` → `1026`) wrecks a chronology quietly, because the
   * row sorts to the far end of the file where nobody looks (QA-015).
   *
   * **A warning, never a refusal.** A genuinely historical fact is a thing this
   * product exists to hold: the register archive goes back to 2011, an
   * imported row may be older, and a hard cutoff would block exactly the
   * material the migration is for. The purpose is typo detection.
   *
   * **At input time only**, which is what keeps it out of everything the brief
   * excludes: nothing rendered from the corpus is touched, no stored record is
   * re-examined, and no ordinary multi-year proceeding comes near the
   * threshold. A date somebody is typing is the one moment a typo can still be
   * cheap to fix.
   *
   * The threshold is **25 years**, rolling. It sits well outside any Estonian
   * legislative file a lawyer is working on — those run years, not decades —
   * and comfortably inside the century a mistyped leading digit lands in.
   */
  var IMPLAUSIBLE_YEARS_AGO = 25;
  var IMPLAUSIBLE_DATE_HINT = "Kuupäev on ebatavaliselt vana. Kontrolli, kas aasta on õige.";
  /* The same check the other way (FUNA-10): «1.1.99» is 1.1.2099 by the one
     century rule (QA26-DUP-06), and a year that far ahead is as likely a slip
     as one that far back. Named, never refused. */
  var IMPLAUSIBLE_FUTURE_HINT = "Kuupäev on ebatavaliselt kaugel tulevikus. Kontrolli, kas aasta on õige.";

  function ageHintFor(input) {
    var id = input.id ? input.id + "-vanus" : null;
    if (!id) {
      return null;
    }
    var hint = document.getElementById(id);
    if (!hint) {
      hint = document.createElement("span");
      hint.id = id;
      hint.className = "field__hint field__hint--check";
      hint.setAttribute("role", "status");
      /* After the control, and after the calendar trigger that wraps it, so the
         sentence reads under the box rather than between the box and its
         button. */
      var wrap = input.closest(".datepicker") || input;
      if (wrap.parentNode) {
        wrap.parentNode.insertBefore(hint, wrap.nextSibling);
      }
    }
    return hint;
  }

  function checkDateAge(input) {
    var hint = ageHintFor(input);
    if (!hint) {
      return;
    }
    var parsed = parseEstonian(input.value);
    var floor = new Date();
    floor.setFullYear(floor.getFullYear() - IMPLAUSIBLE_YEARS_AGO);
    var ceiling = new Date();
    ceiling.setFullYear(ceiling.getFullYear() + IMPLAUSIBLE_YEARS_AGO);
    var implausible = !parsed
      ? ""
      : parsed < floor
        ? IMPLAUSIBLE_DATE_HINT
        : parsed > ceiling
          ? IMPLAUSIBLE_FUTURE_HINT
          : "";
    if (implausible) {
      hint.textContent = implausible;
      /* `aria-describedby` rather than `aria-invalid`: the value is accepted,
         and marking it invalid would tell a screen reader the save will fail.
         Added to the list rather than replacing it, so the weekend notice
         below and a refusal's id stay named beside it. */
      addDescribedBy(input, hint.id);
    } else {
      hint.textContent = "";
      removeDescribedBy(input, hint.id);
    }
  }

  document.addEventListener("input", function (event) {
    var input = event.target;
    if (input && input.matches && input.matches("input[data-datepicker]")) {
      checkDateAge(input);
    }
  });

  /* `aria-describedby` is a list of ids, and more than one sentence may
     describe a date box at once — a refusal, the age check, the weekend
     notice. Each adds and removes only its own id. */
  function addDescribedBy(input, id) {
    var ids = (input.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    if (ids.indexOf(id) === -1) {
      ids.push(id);
      input.setAttribute("aria-describedby", ids.join(" "));
    }
  }

  function removeDescribedBy(input, id) {
    var ids = (input.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    var kept = ids.filter(function (each) {
      return each !== id;
    });
    if (kept.length === ids.length) {
      return;
    }
    if (kept.length) {
      input.setAttribute("aria-describedby", kept.join(" "));
    } else {
      input.removeAttribute("aria-describedby");
    }
  }

  /* ---- A weekend or a public holiday is pointed out, never refused -------
   * `24.06.2027 valitud kuupäev on riigipüha (jaanipäev).` under the box, the
   * moment somebody types, picks in the calendar or presses a quick-date chip
   * — and nothing else: no `aria-invalid`, no refusal, the save goes through
   * (docs/adr/0197). It catches a finger one row off in the calendar; a
   * deadline that genuinely lands on a Sunday is recorded as written.
   *
   * **The holidays are the server's.** `app/core/holidays.py` is the only
   * place a riigipüha is defined; this asks `core:public_holidays` for a year
   * once, keeps the answer (and the request in flight) in `holidayYears`, and
   * reads it. A weekend needs no rule and is worked out here. A failed request
   * leaves the weekend sentences working and is never an error on the page.
   *
   * **After a change, never on load.** A box drawn already holding a Saturday
   * says nothing until somebody changes it: every edit form re-showing a
   * recorded date would otherwise carry a sentence nobody asked about, and
   * the moment that matters is the moment a day is chosen. So the listener is
   * `input` *and* `change` — the calendar fires both, a quick-date chip
   * (static/js/ux.js `bindQuickDates`) fires only `change`, typing only
   * `input` — and it is delegated on `document`, so a box an HTMX swap
   * brings in works without binding.
   *
   * **Only for a day somebody chose.** A box in a `Täpsus` control that is
   * not on «Täpne päev» (matters/partials/period_composer.html), a hidden
   * `periodfields` group (intelligence/partials/fact_fields.html) or any box
   * not shown says nothing: the first day of a month or a quarter is the
   * anchor the server stores, not a day anybody picked. Changing the
   * precision re-reads the boxes already touched. A filter form (`GET`) is a
   * search boundary, not a recorded day, and says nothing either. */
  var HOLIDAYS_URL = "/kuupaevad/riigipuhad/";
  var NOTICE_FIRST_YEAR = 1990;
  var NOTICE_LAST_YEAR = 2100;
  var NOTICE_WEEKEND = { 5: "laupäev", 6: "pühapäev" };
  var holidayYears = new Map();
  var knownHolidays = new Map();
  /* A year whose request failed, and when. Not asked again for a minute —
     an expired session answers every keystroke with a sign-in page — and
     the weekend sentences stand meanwhile. */
  var failedHolidayYears = new Map();
  var HOLIDAYS_RETRY_MS = 60000;
  var noticeCount = 0;

  function holidaysFor(year) {
    var failedAt = failedHolidayYears.get(year);
    if (failedAt !== undefined && Date.now() - failedAt < HOLIDAYS_RETRY_MS) {
      return Promise.resolve(null);
    }
    if (!holidayYears.has(year)) {
      var answer = window
        .fetch(HOLIDAYS_URL + year + "/", {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("riigipühad " + year + ": " + response.status);
          }
          return response.json();
        })
        .then(function (body) {
          var holidays = (body && body.holidays) || {};
          knownHolidays.set(year, holidays);
          return holidays;
        })
        .catch(function () {
          /* A refusal, a sign-in page that is not JSON, no network: asked
             again after `HOLIDAYS_RETRY_MS`, weekends meanwhile. */
          holidayYears.delete(year);
          failedHolidayYears.set(year, Date.now());
          return null;
        });
      holidayYears.set(year, answer);
    }
    return holidayYears.get(year);
  }

  function twoDigits(number) {
    return (number < 10 ? "0" : "") + number;
  }

  function isoDay(date) {
    return (
      date.getFullYear() + "-" + twoDigits(date.getMonth() + 1) + "-" + twoDigits(date.getDate())
    );
  }

  function dateNotice(date, holidays) {
    var written =
      twoDigits(date.getDate()) + "." + twoDigits(date.getMonth() + 1) + "." + date.getFullYear();
    var name = holidays ? holidays[isoDay(date)] : null;
    if (name) {
      return written + " valitud kuupäev on riigipüha (" + name + ").";
    }
    var weekend = NOTICE_WEEKEND[mondayIndex(date)];
    return weekend ? written + " valitud kuupäev on " + weekend + "." : "";
  }

  /* Whether the box holds a day somebody chose, rather than an anchor. */
  function dayIsChosen(input) {
    if (input.form && (input.form.getAttribute("method") || "").toLowerCase() === "get") {
      return false;
    }
    if (input.closest("[hidden], .is-hidden")) {
      return false;
    }
    var composed = input.closest(".precision__group");
    if (composed) {
      var precision = composed.closest(".precision");
      var chosen = precision ? precision.querySelector(".precision__radio:checked") : null;
      return (
        composed.getAttribute("data-precision-for") === "day" &&
        !!chosen &&
        chosen.value === "EXACT"
      );
    }
    var periods = input.closest(".periodfields__group");
    if (periods) {
      return (periods.getAttribute("data-precision") || "").split(" ").indexOf("EXACT") !== -1;
    }
    /* Not laid out at all (a `display: none` ancestor the rules above do not
       name): `getClientRects` is empty for such a box. */
    return input.getClientRects().length > 0;
  }

  function noticeFor(input, create) {
    var id = input.getAttribute("data-date-notice-id");
    var hint = id ? document.getElementById(id) : null;
    if (hint || !create) {
      return hint;
    }
    if (!id) {
      /* A box without an id — the hand-written header editors — still gets
         a unique one for its sentence, kept on the box itself. */
      id = input.id ? input.id + "-paevateade" : "";
      while (!id || document.getElementById(id)) {
        noticeCount += 1;
        id = "kuupaeva-teade-" + noticeCount;
      }
      input.setAttribute("data-date-notice-id", id);
    }
    hint = document.createElement("span");
    hint.id = id;
    hint.className = "field__hint field__hint--check";
    hint.setAttribute("role", "status");
    hint.setAttribute("aria-live", "polite");
    hint.setAttribute("data-date-notice", "");
    /* One fixed order under the box: the box (and its calendar), the age
       check, this sentence. The age check always inserts itself straight
       after the box, so this one goes after the age check when it exists. */
    var wrap = input.closest(".datepicker") || input;
    var age = input.id ? document.getElementById(input.id + "-vanus") : null;
    var after = age && age.parentNode === wrap.parentNode ? age : wrap;
    if (after.parentNode) {
      after.parentNode.insertBefore(hint, after.nextSibling);
      /* Its line appears after the day was chosen, often as the next click is
         on its way to `Salvesta` below it (R4-03): what is under the pointer
         stays there. */
      keepStillBelow(hint, 0);
    }
    /* A live region filled in the task that created it is not announced by
       every screen reader, so a new one starts empty and gets its first text
       on the next frame (`writeNotice`). */
    hint.setAttribute("data-date-notice-new", "");
    window.requestAnimationFrame(function () {
      hint.removeAttribute("data-date-notice-new");
      hint.textContent = hint.getAttribute("data-date-notice-text") || "";
    });
    return hint;
  }

  function writeNotice(hint, text) {
    hint.setAttribute("data-date-notice-text", text);
    if (!hint.hasAttribute("data-date-notice-new") && hint.textContent !== text) {
      hint.textContent = text;
    }
  }

  function showNotice(input, text) {
    var hint = noticeFor(input, !!text);
    if (!hint) {
      return;
    }
    writeNotice(hint, text);
    if (text) {
      addDescribedBy(input, hint.id);
    } else {
      removeDescribedBy(input, hint.id);
    }
  }

  /* `24.06.20` on the way to `24.06.2027` is a whole date to the parser —
     the year 2020 — and while somebody is typing it is not what they mean.
     So typing is read only once the year has four digits; `change` (leaving
     the box, the calendar, a chip) reads a two-digit year too, as the server
     does. */
  var YEAR_STILL_BEING_TYPED = /^\s*\d{1,2}\.\d{1,2}\.\d{0,3}\s*$/;

  function checkDateNotice(input, typing) {
    input.setAttribute("data-date-notice-touched", "");
    if (typing && YEAR_STILL_BEING_TYPED.test(input.value)) {
      showNotice(input, "");
      return;
    }
    var parsed = dayIsChosen(input) ? parseEstonian(input.value) : null;
    var year = parsed ? parsed.getFullYear() : 0;
    if (!parsed || year < NOTICE_FIRST_YEAR || year > NOTICE_LAST_YEAR) {
      showNotice(input, "");
      return;
    }
    if (knownHolidays.has(year)) {
      showNotice(input, dateNotice(parsed, knownHolidays.get(year)));
      return;
    }
    var value = input.value;
    /* The weekend at once; the holiday when its year has arrived. */
    showNotice(input, dateNotice(parsed, null));
    holidaysFor(year).then(function (holidays) {
      if (holidays && input.value === value) {
        safeInit("dateNotice", function () {
          showNotice(input, dayIsChosen(input) ? dateNotice(parsed, holidays) : "");
        });
      }
    });
  }

  ["input", "change"].forEach(function (type) {
    document.addEventListener(type, function (event) {
      var target = event.target;
      if (!target || !target.matches) {
        return;
      }
      safeInit("dateNotice", function () {
        if (target.matches("input[data-datepicker]")) {
          checkDateNotice(target, type === "input");
        } else if (
          type === "change" &&
          target.matches("input[type=radio]") &&
          target.closest(".precision, .choiceset")
        ) {
          /* A precision moved: re-read the boxes already touched in that
             form, so a hint goes with the day box it described. */
          (target.form || document)
            .querySelectorAll("input[data-datepicker][data-date-notice-touched]")
            .forEach(function (input) {
              checkDateNotice(input, false);
            });
        }
      });
    });
  });

  function bindDatePickers(scope) {
    (scope || document).querySelectorAll("input[data-datepicker]").forEach(function (input) {
      if (!once(input, "Datepicker")) {
        return;
      }
      var wrap = document.createElement("span");
      wrap.className = "datepicker";
      input.parentNode.insertBefore(wrap, input);
      wrap.appendChild(input);

      var trigger = document.createElement("button");
      trigger.type = "button";
      trigger.className = "datepicker__trigger";
      trigger.setAttribute("aria-expanded", "false");
      trigger.setAttribute("aria-label", "Ava kalender");
      trigger.textContent = "📅";
      wrap.appendChild(trigger);

      var panel = document.createElement("div");
      panel.className = "datepicker__panel";
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", "Vali kuupäev");
      panel.hidden = true;
      wrap.appendChild(panel);

      liftOutOfLabel(input);

      /* Opening puts the cursor on the day the arrow keys start from — the
         chosen one, else today — as the dialog pattern does (JUX-008). */
      trigger.addEventListener("click", function () {
        if (panel.hidden) {
          buildCalendar(panel, input, parseEstonian(input.value) || tallinnDate());
          panel.hidden = false;
          placePanel(panel);
          trigger.setAttribute("aria-expanded", "true");
          focusActiveDay(panel);
        } else {
          closePicker(panel);
        }
      });

      /* Escape closes it and returns focus to the box, and a click anywhere
         else closes it too — a floating panel that stays open until its own
         button is clicked again is the disclosure people report as stuck.

         `preventDefault()` says the key has been handled: Escape here closes
         the calendar and nothing else, so a surrounding panel that also closes
         on Escape can leave itself open (2026-10-17 audit, JUX-007). */
      wrap.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && !panel.hidden) {
          event.preventDefault();
          closePicker(panel);
          input.focus();
        }
      });
    });
  }

  /* One outside-close for every date picker on the page, not one per input.
   *
   * Two reasons. Each picker used to add its own document listener, so a page
   * that swapped in date fields several times accumulated a listener per field
   * ever rendered, most of them holding a detached panel.
   *
   * And containment is read from the event's composed path rather than from the
   * live tree. The path is captured when the event is dispatched, so it still
   * names the calendar even if the handler that ran first has since replaced
   * the node that was clicked — which is exactly what month navigation does.
   * `contains()` is the fallback for anything that does not implement it. */
  function clickedInside(event, element) {
    if (typeof event.composedPath === "function") {
      return event.composedPath().indexOf(element) !== -1;
    }
    return element.contains(event.target);
  }

  document.addEventListener("click", function (event) {
    document.querySelectorAll(".datepicker__panel").forEach(function (panel) {
      if (panel.hidden) {
        return;
      }
      var wrap = panel.closest(".datepicker");
      if (wrap && !clickedInside(event, wrap)) {
        closePicker(panel);
      }
    });
  });

  /* ---- Choosing a chip clears the name typed beside it -------------------
   * Adressaat can be answered twice on one form: by picking an institution
   * that exists, or by typing one that does not. The server resolves that with
   * a fixed rule — a typed name wins, because on `Muuda teemat` the chip group
   * always carries the addressee the Matter already has and nothing could
   * otherwise be replaced by typing.
   *
   * That rule is right and it is invisible. Somebody who types a name, changes
   * their mind and clicks an existing chip has plainly chosen the chip, and the
   * page should show them that the text no longer counts. So it empties the
   * box.
   *
   * Enhancement only. With scripting off the server behaves identically — the
   * typed name still wins — which is why this clears the input rather than
   * deciding anything (app/matters/matter_edit_services.py `resolve_addressee`).
   */
  function bindExclusiveName(scope) {
    (scope || document).querySelectorAll("[data-clears]").forEach(function (box) {
      if (!once(box, "ExclusiveName")) {
        return;
      }
      var group = box.getAttribute("data-clears");
      var field = document.getElementById(box.getAttribute("data-clears-field"));
      if (!field) {
        return;
      }
      box.querySelectorAll('input[type="radio"][name="' + group + '"]').forEach(function (radio) {
        radio.addEventListener("change", function () {
          if (radio.checked && field.value !== "") {
            field.value = "";
            /* Said out loud, because on `Uus teema` the box this empties is a
               hidden carrier with a chip standing for it — and a chip nobody
               took away is an answer the form no longer holds. Untrusted, so
               nothing reads it as somebody typing (`bindOrganisationPickers`). */
            field.dispatchEvent(new Event("input", { bubbles: true }));
          }
        });
      });
    });
  }

  /* ---- One control for «which institution?» -------------------------------
   *
   * `Uus teema` used to ask its two counterparty questions through three
   * controls each — a row of quick chips, a `<details>` reading «Vali
   * nimekirjast (N)» with a search box inside it, and a separate «Uus saatja» /
   * «Uus adressaat» text field somewhere else again. Three interactions to
   * learn, and the person had to decide which of them they were on before they
   * could type a letter.
   *
   * This is the one that replaced them:
   *
   *     Otsi kõigepealt olemasolevat. Kui seda ei ole, lisa sama välja kaudu uus.
   *
   * **Typing is not creating, and that boundary is the whole design.** The box
   * has no `name` and posts nothing. What it does is *find* — over the chips
   * already in the document, which are the real form controls for every
   * institution in the catalogue, so choosing a result ticks a control rather
   * than describing one and no request is made to select an existing body. Only
   * `+` writes, and what it writes is the typed name into `sender_name` /
   * `addressee_name` — the fields that have always carried a body the catalogue
   * does not hold. Nothing here creates an `Organisation`, at any point, under
   * any key (task §9, §25).
   *
   * **And the server still decides what a name means.** `+` on a spelling the
   * catalogue already holds selects that row here, because feedback a person
   * can see beats a surprise after the save — but that is *feedback*. The
   * decision is `app.organisations.services.resolve_organisation_name` inside
   * the save's own transaction: reuse an exact or alias match, create only a
   * genuinely new body, refuse a spelling that names two. The normalisation
   * below folds case and diacritics the way `normalize_for_matching` does so
   * that the same things look the same on screen; it is not a second definition
   * of identity and nothing is decided by it (task §10, §21, docs/adr/0073).
   *
   * Progressive enhancement throughout. With scripting off the shortlist is
   * still visible and tickable and the `<noscript>` block carries the rest of
   * the catalogue and the typed-name box; none of that is in the document here
   * (templates/matters/partials/organisation_picker.html).
   */

  /* Enough rows to choose from, few enough that the panel stays a list. Beyond
     this the query is the wrong length rather than the list being too short —
     refining brings the wanted row up, because the ranking puts exact and
     prefix matches first. */
  var ORGANISATION_RESULT_LIMIT = 20;

  /* Casefold, strip diacritics, collapse whitespace — `app.core.text
     .normalize_for_matching`, as far as a browser needs it. Comparison only:
     `data-aliases` arrives already normalised by the server, so this exists to
     put the *typed* text and the *rendered* label into the same shape. */
  function normalisedOrganisationName(value) {
    return (value || "")
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/\s+/g, " ")
      .trim();
  }

  function bindOrganisationPickers(scope) {
    (scope || document).querySelectorAll("[data-orgfind]").forEach(function (picker) {
      if (!once(picker, "OrgPicker")) {
        return;
      }
      /* The `<noscript>` fallback is only inert in a page the browser parsed
         with scripting on. A picker that arrives in an htmx swap was parsed by
         DOMParser, which parses with scripting off, so the fallback's text box
         becomes a live control named like the hidden carrier — posted after it,
         read last by the server, and empty. That is how a new institution added
         with `+` vanished on save with «Vali …» (docs/adr/0144 §4). Scripting
         is on here by definition, so the fallback goes. */
      picker.querySelectorAll("noscript").forEach(function (fallback) {
        fallback.remove();
      });
      var box = picker.querySelector("[data-orgfind-input]");
      var add = picker.querySelector("[data-orgfind-add]");
      var results = picker.querySelector(".orgfind__results");
      var chips = picker.querySelector("[data-orgfind-chips]");
      var typed = picker.querySelector("[data-orgfind-typed]");
      var status = picker.querySelector("[role=status]");
      if (!box || !add || !results || !results.id || !chips || !typed) {
        return;
      }

      /* Announced only now that the behaviour exists. Written into the template
         it would describe a listbox nothing can open, which is markup lying to
         a screen reader about what the page does (templates/base.html). */
      box.setAttribute("role", "combobox");
      box.setAttribute("aria-autocomplete", "list");
      box.setAttribute("aria-expanded", "false");
      box.setAttribute("aria-controls", results.id);
      results.setAttribute("role", "listbox");
      results.setAttribute("aria-label", "Asutused");

      var options = [];
      var active = -1;

      function chipLabel(chip) {
        var name = chip ? chip.querySelector(".chip__name") : null;
        return name ? name.textContent.trim().replace(/\s*×$/, "") : "";
      }

      /* Every institution this picker offers, read once.
       *
       * The membership cannot change — the whole catalogue is rendered, the
       * shortlist visibly and the rest `hidden` — so this is computed at bind
       * time. Order can and does change — the server ranks the shortlist per
       * reader, and a chosen body becomes a chip wherever it was — which is why
       * results are ranked from the query rather than read off the row. */
      var entries = [];
      var allChips = [];
      chips.querySelectorAll("label.chip").forEach(function (chip) {
        var input = chip.querySelector("input");
        if (!input) {
          return;
        }
        allChips.push({ chip: chip, input: input });
        if (!input.name || !input.value) {
          /* «Määramata» is a real radio with an empty value — it is what makes
             an addressee chosen by mistake unchoosable again — and the
             provisional chip posts nothing at all. Neither names an
             institution, so neither is searchable. */
          return;
        }
        var label = chipLabel(chip);
        entries.push({
          chip: chip,
          input: input,
          name: label,
          key: normalisedOrganisationName(label),
          aliases: (input.getAttribute("data-aliases") || "").split("|").filter(Boolean),
        });
      });

      function announce(text) {
        if (status) {
          status.textContent = text;
        }
      }

      /* Ranked the way task §6 asks, and the tie-break is the label so that two
         readers with the same query see the same list in the same order. */
      function score(entry, needle) {
        if (entry.key === needle) {
          return 0;
        }
        if (entry.aliases.indexOf(needle) !== -1) {
          return 1;
        }
        if (entry.key.indexOf(needle) === 0) {
          return 2;
        }
        if (entry.key.indexOf(needle) !== -1) {
          return 3;
        }
        var hit = entry.aliases.some(function (alias) {
          return alias.indexOf(needle) !== -1;
        });
        return hit ? 4 : -1;
      }

      function matching(needle) {
        var found = [];
        entries.forEach(function (entry) {
          var rank = score(entry, needle);
          if (rank >= 0) {
            found.push({ entry: entry, rank: rank });
          }
        });
        found.sort(function (a, b) {
          return a.rank - b.rank || a.entry.name.localeCompare(b.entry.name, "et");
        });
        return found.map(function (item) {
          return item.entry;
        });
      }

      /* The spelling that already *is* an institution, canonically or through a
         recorded alias. `+` on one of these selects the row rather than
         proposing the word — the same answer the server would reach, given
         early enough for somebody to see it (task §10). */
      function exactEntry(needle) {
        var found = null;
        entries.forEach(function (entry) {
          if (found) {
            return;
          }
          if (entry.key === needle || entry.aliases.indexOf(needle) !== -1) {
            found = entry;
          }
        });
        return found;
      }

      function setActive(index) {
        if (active >= 0 && options[active]) {
          options[active].setAttribute("aria-selected", "false");
          options[active].classList.remove("is-active");
        }
        active = index;
        if (active >= 0 && options[active]) {
          var option = options[active];
          option.setAttribute("aria-selected", "true");
          option.classList.add("is-active");
          box.setAttribute("aria-activedescendant", option.id);
          if (option.scrollIntoView) {
            option.scrollIntoView({ block: "nearest" });
          }
        } else {
          box.removeAttribute("aria-activedescendant");
        }
      }

      function closeResults() {
        results.hidden = true;
        results.textContent = "";
        options = [];
        active = -1;
        box.setAttribute("aria-expanded", "false");
        box.removeAttribute("aria-activedescendant");
      }

      function openResults(found) {
        results.textContent = "";
        options = [];
        active = -1;
        box.removeAttribute("aria-activedescendant");

        if (!found.length) {
          var empty = document.createElement("p");
          empty.className = "orgfind__empty";
          /* An option rather than loose text: the only valid child of a listbox
             is an option. Disabled, because there is nothing here to choose,
             and never pushed onto `options`, so the arrows skip it. */
          empty.setAttribute("role", "option");
          empty.setAttribute("aria-disabled", "true");
          empty.setAttribute("aria-selected", "false");
          empty.textContent = "Asutust ei leitud — lisa see nupuga +";
          results.appendChild(empty);
          announce("Asutust ei leitud");
        } else {
          found.slice(0, ORGANISATION_RESULT_LIMIT).forEach(function (entry, index) {
            var option = document.createElement("div");
            option.className = "orgfind__option";
            option.id = results.id + "-" + index;
            option.setAttribute("role", "option");
            option.setAttribute("aria-selected", "false");
            /* Reachable by the arrows and by the pointer, never by Tab: a
               listbox is one stop, and the `+` is the next one. */
            option.setAttribute("tabindex", "-1");
            /* textContent, so an institution named with a tag stays a name. */
            option.textContent = entry.name;
            option.addEventListener("mousedown", function (event) {
              /* Before the blur, so the box does not lose focus and close this
                 list out from under the click. */
              event.preventDefault();
            });
            option.addEventListener("click", function () {
              choose(entry);
            });
            results.appendChild(option);
            options.push(option);
          });
          announce(
            found.length > ORGANISATION_RESULT_LIMIT
              ? found.length + " sobivat asutust, näidatakse " + ORGANISATION_RESULT_LIMIT
              : found.length === 1
                ? "1 sobiv asutus"
                : found.length + " sobivat asutust"
          );
        }
        results.hidden = false;
        box.setAttribute("aria-expanded", "true");
      }

      /* What is on screen, from the query and from what has been answered.
       *
       * One rule for every chip, and the first half of it is task §8: a chip
       * that is an answer is never hidden. Not while somebody is searching for
       * the next sender, not because it was never in the shortlist, not because
       * the reader chose it rather than a person. The second half is §6: with a
       * query in the box the quick choices give way to the results. */
      function paint() {
        var needle = normalisedOrganisationName(box.value);
        allChips.forEach(function (item) {
          if (item.input.checked) {
            item.chip.hidden = false;
            return;
          }
          item.chip.hidden = needle
            ? true
            : item.chip.hasAttribute("data-orgfind-tail");
        });
        add.disabled = !box.value.trim();
        if (needle) {
          openResults(matching(needle));
        } else {
          closeResults();
          announce("");
        }
      }

      function clearQuery() {
        box.value = "";
        paint();
      }

      /* «A person answered this», said out loud.
       *
       * It exists because a listener cannot tell a value the page wrote from
       * one somebody gave: `event.isTrusted` is exactly right for a click on a
       * radio and useless here, where a person's choice reaches the control
       * through this function. So the picker says so itself, from the chip row,
       * and only ever on a path a person started.
       *
       * Nothing listens today — the one consumer was the Adressaat default,
       * withdrawn from `Uus teema` with the question (docs/adr/0090 §5). It is
       * kept because it is the picker's own statement about its own control,
       * and the alternative is for the next consumer to re-derive the
       * distinction from `isTrusted` and get it wrong the same way. */
      function declareAnswer() {
        chips.dispatchEvent(new CustomEvent("orgfind:answer", { bubbles: true }));
      }

      function choose(entry) {
        /* A radio unchecks its group by itself, which is what keeps Adressaat
           single-valued; a checkbox does not, which is what lets a Matter
           arrive from several bodies (task §7). */
        entry.input.checked = true;
        entry.chip.hidden = false;
        entry.input.dispatchEvent(new Event("change", { bubbles: true }));
        declareAnswer();
        clearQuery();
        box.focus();
        announce("Valitud: " + entry.name);
      }

      /* The chip standing for a body that does not exist yet.
       *
       * Built to match what the server renders for a refused save, so the two
       * states are one state: nameless, checked, dashed, and holding nothing
       * but the typed name. It posts nothing — the hidden field beside it is
       * what the server reads. */
      function syncProvisional() {
        var value = typed.value.trim();
        var chip = chips.querySelector("[data-orgfind-provisional]");
        if (!value) {
          if (chip) {
            chip.remove();
          }
          return;
        }
        if (!chip) {
          chip = document.createElement("label");
          chip.className = "chip chip--provisional";
          chip.setAttribute("data-orgfind-provisional", "");
          var input = document.createElement("input");
          input.type = "checkbox";
          input.className = "chip__input";
          input.checked = true;
          input.setAttribute("data-orgfind-provisional-input", "");
          var text = document.createElement("span");
          text.className = "chip__name";
          text.appendChild(document.createTextNode(value));
          var clear = document.createElement("span");
          clear.className = "chip__clear";
          clear.setAttribute("aria-hidden", "true");
          clear.textContent = "×";
          text.appendChild(clear);
          chip.appendChild(input);
          chip.appendChild(text);
          chips.insertBefore(chip, chips.firstChild);
          return;
        }
        var name = chip.querySelector(".chip__name");
        if (name && name.firstChild) {
          name.firstChild.nodeValue = value;
        }
        chip.querySelector("input").checked = true;
      }

      function setTyped(value) {
        typed.value = value;
        syncProvisional();
        /* Untrusted on purpose: this *is* the picker writing, not somebody
           typing into the box, and what it means is said by `orgfind:answer`
           instead. */
        typed.dispatchEvent(new Event("input", { bubbles: true }));
        typed.dispatchEvent(new Event("change", { bubbles: true }));
      }

      function addTyped() {
        var raw = box.value.replace(/\s+/g, " ").trim();
        if (!raw) {
          return;
        }
        var known = exactEntry(normalisedOrganisationName(raw));
        if (known) {
          /* Already an institution, so this is that institution — never a
             second row spelled the same way (task §10). */
          choose(known);
          return;
        }
        setTyped(raw);
        declareAnswer();
        clearQuery();
        box.focus();
        announce("Lisatud uue asutusena: " + raw);
      }

      box.addEventListener("input", paint);

      box.addEventListener("keydown", function (event) {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          if (!options.length) {
            return;
          }
          event.preventDefault();
          var step = event.key === "ArrowDown" ? 1 : -1;
          var next = active + step;
          if (next < 0) {
            next = options.length - 1;
          }
          if (next >= options.length) {
            next = 0;
          }
          setActive(next);
          return;
        }
        if (event.key === "Escape") {
          if (!results.hidden) {
            event.preventDefault();
            closeResults();
          }
          return;
        }
        if (event.key === "Enter") {
          /* Never a submit, and never an add.
           *
           * This is a search box inside a long form, so an unguarded Enter
           * would file the Teema — and an Enter that fell through to «add new»
           * would file a duplicate institution under a name the person was
           * about to select from the list below. An existing result always
           * wins, and with nothing highlighted the keystroke does nothing at
           * all (task §19). */
          event.preventDefault();
          if (active >= 0 && options[active]) {
            options[active].click();
          }
        }
      });

      add.addEventListener("click", addTyped);

      /* ---- The list closes when the field is done with ---------------------
       *
       * A combobox's list belongs to the control that opened it. This one had
       * no way to close except Escape or emptying the box, so a reader who
       * searched `Kliima`, ticked the ministry from the results and tabbed on
       * to `Valdkonnad` left a panel of institutions standing open over the
       * next field — and on `Uus teema`, with two of these on one form, over
       * the other picker as well (post-QA R2-10).
       *
       * **Read from `document.activeElement` after the fact, never from
       * `relatedTarget`.** Clicking a result must still select it, and there
       * the sequence is `mousedown` (which the option cancels, so focus never
       * moves) → `mouseup` → `click`; clicking `+` moves focus to a button
       * inside this picker; clicking a chip moves it to that chip's checkbox.
       * All three are still inside `picker` on the next task, so none of them
       * closes the list out from under the click it was starting. Only focus
       * genuinely leaving does — including focus going nowhere at all, which is
       * what a click on the page background produces and which `relatedTarget`
       * reports as `null` indistinguishably from a browser that does not set
       * it.
       *
       * Escape, the arrows and Enter are untouched above; this adds a way out,
       * it does not replace one. */
      picker.addEventListener("focusout", function () {
        window.setTimeout(function () {
          if (!picker.contains(document.activeElement)) {
            closeResults();
          }
        }, 0);
      });

      /* And a way back in. Focus returning to a box that still holds a query
         re-opens the list it would otherwise have to be retyped to see —
         without it, closing on blur would have turned a search somebody left
         and came back to into a dead control. */
      box.addEventListener("focus", function () {
        if (box.value.trim() && results.hidden) {
          paint();
        }
      });

      /* Anything that changes what is ticked repaints, wherever it came from —
         a click on a chip, the intake reader's autofill, «Kasuta» on a
         suggestion.
         A body the reader chose is an answer like any other, and §8 says an
         answer is visible: the shortlist it is not in is not a reason to hide
         it (task §16). */
      picker.addEventListener("change", function (event) {
        var target = event.target;
        if (target && target.hasAttribute && target.hasAttribute("data-orgfind-provisional-input")) {
          if (!target.checked) {
            /* Letting go of the typed name is answering the question too. */
            setTyped("");
            declareAnswer();
          }
          paint();
          return;
        }
        paint();
      });

      /* The typed carrier can be written from outside as well as from here, so
         it is listened to rather than only set. */
      typed.addEventListener("input", function () {
        syncProvisional();
        paint();
      });

      syncProvisional();
      paint();
    });
  }

  /* Arriving from a number: put the reader on the rows.
   *
   * Every figure on Ulevaade links to `...#tulemused`, and a filtered register
   * opens with a search box, a status strip and a narrowing panel that expands
   * itself whenever a filter is active. The browser scrolls to the fragment on
   * its own; what it does not reliably do is *focus* it, so a keyboard or
   * screen-reader user landed at the top of the document and had to tab past
   * every control to reach the list they clicked a number to see.
   *
   * `preventScroll` because the browser has already scrolled, and focusing
   * again would fight it. Progressive: with JavaScript off the fragment still
   * scrolls, which is the part that matters most. */
  function focusFragmentTarget() {
    if (window.location.hash !== "#tulemused") return;
    var results = document.getElementById("tulemused");
    if (!results) return;
    try {
      results.focus({ preventScroll: true });
    } catch (error) {
      results.focus();
    }
  }

  /* ---- How many are chosen ------------------------------------------------
   * A count beside the label, for the rows where the chips wrap onto three
   * lines and "did I tick Ehitus?" costs a scan. Reads the controls the page
   * already has; adds nothing to what is posted.
   */
  function bindChipCounts(scope) {
    (scope || document).querySelectorAll("[data-chipcount-for]").forEach(function (badge) {
      if (!once(badge, "ChipCount")) {
        return;
      }
      var key = badge.getAttribute("data-chipcount-for");
      var form = badge.closest("form");
      if (!form) {
        return;
      }
      /* Either a field name — every chip in the group, wherever it is rendered
         — or one element's id, which is how the file input is counted.
         The `_other` twin is included for the same reason `bindSuggestionUse`
         looks it up: Saatja is one logical set split across two fields because
         a checkbox group cannot be rendered in two places without being two
         fields, and a count that read only the shortlist said «1 valitud» over
         two ticked bodies (app/matters/organisation_fields.py). */
      var byName = form.querySelectorAll(
        'input[name="' + key + '"], input[name="' + key + '_other"]'
      );
      var single = document.getElementById(key);
      var sources = byName.length ? Array.prototype.slice.call(byName) : single ? [single] : [];
      if (!sources.length) {
        return;
      }
      /* Files the server is holding count as chosen, because they are: the
         next save files them. Counting only `input.files` would have said
         "1 valitud" over a list of two rows — and once `Uus teema` began
         uploading a chosen file straight away, `input.files` is empty on the
         ordinary path and the count would have read nothing at all.

         Two lists, looked up per sync rather than once: both are replaced
         wholesale, the staged one on every answer from the staging routes
         (static/js/app.js above, app/documents/pending.py). */
      var lists = key === "id_files" ? ["hoitud-failid", "intake-failid"] : [];
      /* The provisional answers, which are selections like any other.
       *
       * A body named through the picker's `+` is on screen as a checked chip,
       * it is what the form will post, and it is exactly as chosen as a
       * ministry ticked from the catalogue — but it posts through
       * `sender_name` rather than through the checkbox group, so a count that
       * read only the group said «1 valitud» over two visible chips and
       * nothing at all over one (post-QA R2-11).
       *
       * Found through the picker each group input lives in rather than from a
       * field name written into the template, so the two counterparty
       * questions and both forms that ask them get this from one rule. A
       * control that is *not* inside a picker — `Uus saatja` on `Saabunud` —
       * finds none, and its typed text stays uncounted, which is the other half
       * of the rule: typing is not selecting, and only `+` commits. */
      var typedCarriers = [];
      sources.forEach(function (input) {
        var picker = input.closest ? input.closest("[data-orgfind]") : null;
        var carrier = picker ? picker.querySelector("[data-orgfind-typed]") : null;
        if (carrier && typedCarriers.indexOf(carrier) === -1) {
          typedCarriers.push(carrier);
        }
      });
      var sync = function () {
        var count = single && sources[0] === single
          ? (single.files || []).length
          : sources.filter(function (input) {
              return input.checked && input.value !== "";
            }).length;
        typedCarriers.forEach(function (carrier) {
          if (carrier.value.trim()) {
            count += 1;
          }
        });
        lists.forEach(function (id) {
          var list = document.getElementById(id);
          if (list) {
            count += list.querySelectorAll(".dropzone__file").length;
          }
        });
        badge.textContent = count ? count + " valitud" : "";
      };
      sources.forEach(function (input) {
        input.addEventListener("change", sync);
      });
      /* `+` writes the carrier and says so with `input`; `×` on the provisional
         chip and `bindExclusiveName` empty it and say so the same way. One
         listener covers all three, because all three are the same event about
         the same control (`bindOrganisationPickers` `setTyped`). */
      typedCarriers.forEach(function (carrier) {
        carrier.addEventListener("input", sync);
        carrier.addEventListener("change", sync);
      });
      sync();
    });
  }

  /* ---- The Hetkeseis tooltip ----------------------------------------------
   * Hover and focus are CSS. Two things are not, and both are corrections
   * rather than behaviour:
   *
   *  - a bubble must open inside the window, so it is measured once it is
   *    visible and slid sideways until both of its edges are on screen;
   *  - Escape closes it, which a CSS `:hover` cannot hear. Suppression lasts
   *    until the pointer or the focus leaves the chip, so the next hover shows
   *    it again rather than the chip staying mute.
   *
   * **Slid, not flipped.** The first version only knew the right edge: a chip
   * near it opened its bubble leftwards from the chip's own right edge. On a
   * phone that is most chips, and a bubble as wide as the screen anchored to a
   * chip in the middle of it then hung off the *left* edge instead — at 320px
   * the `Hetkeseis` text started 134px off screen (live QA, 9 October 2026).
   * Measuring both edges and moving the bubble by exactly the overflow keeps it
   * as close to its chip as the window allows, at every width; the stylesheet's
   * `max-width` guarantees there is always room for the whole of it.
   *
   * With scripting off the tooltip still opens on hover and on focus and still
   * closes when either leaves; only the sliding and Escape are missing
   * (Uus teema redesign §8).
   */
  var STAGE_HELP_MARGIN = 8;

  function bindStageHelp(scope) {
    (scope || document).querySelectorAll(".chip--explained").forEach(function (chip) {
      if (!once(chip, "StageHelp")) {
        return;
      }
      var bubble = chip.querySelector(".stagehelp");
      if (!bubble) {
        return;
      }
      var place = function () {
        chip.classList.remove("is-suppressed");
        bubble.style.left = "";
        var box = bubble.getBoundingClientRect();
        if (!box.width) {
          return;
        }
        var view = document.documentElement.clientWidth;
        var shift = 0;
        if (box.right > view - STAGE_HELP_MARGIN) {
          shift = view - STAGE_HELP_MARGIN - box.right;
        }
        // The left edge wins: a bubble that cannot fit at all is read from its
        // first word, and the stylesheet's `max-width` means it always fits.
        if (box.left + shift < STAGE_HELP_MARGIN) {
          shift = STAGE_HELP_MARGIN - box.left;
        }
        if (shift) {
          bubble.style.left = Math.round(shift) + "px";
        }
      };
      var clear = function () {
        chip.classList.remove("is-suppressed");
      };
      chip.addEventListener("mouseenter", place);
      chip.addEventListener("mouseleave", clear);
      chip.addEventListener("focusin", place);
      chip.addEventListener("focusout", clear);
      chip.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          chip.classList.add("is-suppressed");
        }
      });
    });
  }

  /* ---- The explanation beside a Seis figure ---------------------------------
   * components/seis.html, `help`: Minu asjad's «teemat menetluses». Hover and
   * focus open it in CSS, exactly as the Hetkeseis bubble above opens; this
   * adds what CSS cannot do:
   *
   *  - a **tap** opens it. A touch screen has no hover, and a tapped button is
   *    not reliably focused (Safari never focuses one), so the button toggles
   *    `is-open` itself, and a tap anywhere else closes it again;
   *  - **Escape** closes it, suppressed until the pointer or focus leaves;
   *  - the bubble is **slid inside the window**, with the same margin and the
   *    same both-edges rule as `bindStageHelp`.
   *
   * The figure's own link is a sibling of the button and is never touched.
   * Without scripting the bubble still opens on hover and on focus.
   */
  function bindSeisHelp(scope) {
    (scope || document).querySelectorAll("[data-seishelp]").forEach(function (item) {
      if (!once(item, "SeisHelp")) {
        return;
      }
      var button = item.querySelector(".seis__info");
      var bubble = item.querySelector(".seis__tip");
      if (!button || !bubble) {
        return;
      }
      var place = function () {
        bubble.style.left = "";
        var box = bubble.getBoundingClientRect();
        if (!box.width) {
          return;
        }
        var view = document.documentElement.clientWidth;
        var shift = 0;
        if (box.right > view - STAGE_HELP_MARGIN) {
          shift = view - STAGE_HELP_MARGIN - box.right;
        }
        if (box.left + shift < STAGE_HELP_MARGIN) {
          shift = STAGE_HELP_MARGIN - box.left;
        }
        if (shift) {
          bubble.style.left = Math.round(shift) + "px";
        }
      };
      var show = function () {
        item.classList.remove("is-suppressed");
        button.setAttribute("aria-expanded", "true");
        place();
      };
      var close = function () {
        item.classList.remove("is-open");
        button.setAttribute("aria-expanded", "false");
      };
      var hovered = false;
      item.addEventListener("mouseenter", function () {
        hovered = true;
        show();
      });
      item.addEventListener("focusin", show);
      item.addEventListener("mouseleave", function () {
        hovered = false;
        item.classList.remove("is-suppressed");
        if (!item.classList.contains("is-open")) {
          button.setAttribute("aria-expanded", "false");
        }
      });
      item.addEventListener("focusout", function (event) {
        if (!item.contains(event.relatedTarget)) {
          item.classList.remove("is-suppressed");
          close();
        }
      });
      button.addEventListener("click", function (event) {
        event.preventDefault();
        if (item.classList.contains("is-open")) {
          close();
          item.classList.add("is-suppressed");
          return;
        }
        item.classList.add("is-open");
        show();
      });
      item.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          close();
          item.classList.add("is-suppressed");
        }
      });
      /* A bubble the pointer opened takes Escape wherever focus is — a
         magnifier user's pointer rests on the figure while focus is elsewhere
         (WCAG 1.4.13, A11Y-06). Moving off and back shows it again. */
      document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && hovered && !item.contains(event.target)) {
          close();
          item.classList.add("is-suppressed");
        }
      });
      document.addEventListener("click", function (event) {
        if (item.classList.contains("is-open") && !item.contains(event.target)) {
          close();
        }
      });
    });
  }

  /* ---- Õigusakt -> Hetkeseis guidance, on Uus teema and Muuda teemat -------
   * Once an `Õigusakt` is chosen, the `Hetkeseis` chips that do not normally
   * fit it get `chip--atypical`, which draws them quieter, and their
   * explanation gains one sentence saying so (`atypical_note`). That is all
   * this does (app/workflow/stage_guidance.py, docs/adr/0130).
   *
   *  - Two states only: a chip has the class or it does not.
   *  - Nothing is disabled, hidden, unticked or validated. A dimmed chip stays
   *    a radio like any other, and a chosen one looks chosen — the stylesheet
   *    stops dimming at `:checked`, so this never has to know what is chosen.
   *  - One instrument is chosen at a time since the one-instrument rule
   *    (docs/adr/0070, amendment of 2026-10-09). The one choice that stands
   *    for several — «Jäta alles» on a Matter that already holds them — names
   *    every key in `data-instrument-keys`, and those still combine by UNION:
   *    a stage stays normal if it is normal for at least one of them.
   *  - Nothing chosen («Määramata»), or an instrument the matrix has no row
   *    for, means no guidance at all — every chip normal.
   *
   * Keys, never labels: `data-instrument-key` on each `Õigusakt` input and
   * `data-stage-key` on each `Hetkeseis` input; `Määramata` has no key and is
   * never touched. The matrix arrives as JSON from the server, so there is one
   * copy of it, in Python — and the edit page reads the same one.
   */
  /* ---- What `Pealkiri` says about the act ----------------------------------
   * Read here, in the page, so typing waits for nothing. The rules are the ones
   * the department uses in Lovable, onto this vocabulary's keys, with two
   * differences: `Muu siseriiklik` and `Muu ELi dokument` are never chosen,
   * because each opens a box that must be filled in; and a title about the
   * Chamber's own proposal chooses nothing (docs/adr/0130, amendment of
   * 2026-12-24).
   */

  /* The bill's own number: one «235 SE», at the end of the title, in brackets
     or not, with only bracketed remarks after it — and not a document *about* a
     bill. True or false; the number itself is not kept. */
  function titleHasBillNumber(title) {
    var text = title.normalize("NFC").trim();
    var numbers = {};
    var each = /(^|[^\p{L}\p{N}_])(\d{1,4})\s*SE(?![\p{L}\p{N}_])/giu;
    var found;
    while ((found = each.exec(text)) !== null) {
      numbers[found[2]] = true;
    }
    if (Object.keys(numbers).length !== 1) {
      return false;
    }
    var own = /^(.*?)(?:^|[^\p{L}\p{N}_])(\d{1,4})\s*SE\s*\)?\s*(?:\([^()]*\)\s*)*$/isu.exec(text);
    if (!own) {
      return false;
    }
    var before = own[1].toLowerCase();
    return (
      /\p{L}{3,}/u.test(before) &&
      !/(^|[^\p{L}])(arvamus|pöördumi|märgukir|kiri|kirja|tagasiside|kommentaar|seisukoh|vastus|ettepanek)|eelnõu(le|de|dele)(\s|$)/u.test(
        before
      )
    );
  }

  /* The `Õigusakt` key a title names, or "" when it names none for certain. */
  function instrumentFromTitle(title) {
    var text = title.normalize("NFC").toLowerCase();
    var words = text.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
    var has = function (pattern) {
      return words.some(function (word) {
        return pattern.test(word);
      });
    };
    var followedBy = function (first, then) {
      var at = words.findIndex(function (word) {
        return first.test(word);
      });
      return (
        at !== -1 &&
        words.slice(at + 1).some(function (word) {
          return then.test(word);
        })
      );
    };
    var ACT = /seadus(e|t|te|tes|tik|tiku|tikku)?$/u;
    var REGULATION = /^määrus/u;
    var DIRECTIVE = /^direktiiv/u;
    var DRAFT = /^eelnõu/u;
    var PROPOSAL = /^ettepanek/u;

    if (has(/^vtk$/u) || has(/^väljatöötamiskavatsus/u) || /väljatöötamise\s+kavatsus/u.test(text)) {
      return "vtk";
    }
    if (titleHasBillNumber(title)) {
      return "seadus";
    }
    var european = has(/^(el|eli)$/u) || /euroopa\s+(liit|liidu|komisjon|parlamen)/u.test(text);
    if (
      /(^|[^\p{L}])(koja|kaubanduskoja|tööstuskoja)\s+(ettepanek|pöördumi|algatus)/u.test(text) ||
      (!european && /^(ettepanek|pöördumi)/u.test(text))
    ) {
      return "";
    }
    if (has(/seaduseelnõu/u) || followedBy(ACT, /^(eelnõu|muutmi)/u)) {
      return "seadus";
    }
    if (
      followedBy(/minist(ri|er)\p{L}*$/u, REGULATION) ||
      /vabariigi\s+valitsuse\s(.*[^\p{L}])?määrus/u.test(text)
    ) {
      return "maarus";
    }
    if (has(/arengukava/u) || /riigi\s?eelarve\s+strateegia/u.test(text)) {
      return "strateegia-arengukava-tegevuskava";
    }
    if (european && has(/konsultatsioon/u)) {
      return "eli-konsultatsioon";
    }
    /* A paper of the Commission's own names other acts without being one. */
    if (
      /euroopa\s+komisjoni\s+(teatis|soovitus)/u.test(text) ||
      (european && /(rohel|valge)\p{L}*\s+raamat/u.test(text))
    ) {
      return "";
    }
    var directive =
      followedBy(DIRECTIVE, PROPOSAL) ||
      (followedBy(DIRECTIVE, DRAFT) && !has(REGULATION)) ||
      /euroopa\s+parlamendi\s+ja\s+nõukogu(?!\p{L}).*direktiiv/u.test(text);
    var regulation =
      followedBy(REGULATION, PROPOSAL) ||
      (european && has(REGULATION) && has(DRAFT)) ||
      /euroopa\s+parlamendi\s+ja\s+nõukogu(?!\p{L}).*määrus/u.test(text) ||
      /euroopa\s+komisjoni\s+(delegeeritud\s+määrus|rakendusmäärus|määrus)/u.test(text);
    if (directive === regulation) {
      return "";
    }
    return directive ? "direktiiv" : "el-maarus";
  }

  function bindStageGuidance(scope) {
    (scope || document).querySelectorAll("[data-stage-guidance]").forEach(function (row) {
      if (!once(row, "StageGuidance")) {
        return;
      }
      var source = document.getElementById(row.getAttribute("data-stage-guidance"));
      var form = row.closest("form");
      if (!source || !form) {
        return;
      }
      var guidance;
      try {
        guidance = JSON.parse(source.textContent);
      } catch (error) {
        return;
      }
      var always = guidance.always || [];
      var byInstrument = guidance.instruments || {};
      var note = guidance.atypical_note || "";
      /* The conservative prefill (docs/adr/0130, amendment of 2026-10-09, «a
         stage chosen from the instrument»). `Uus teema` only — the payload
         carries no `prefill` on `Muuda teemat`. Rules:
          - only on a `Hetkeseis` that arrived empty and nobody has touched: a
            refused save that comes back holding a stage counts as touched;
          - only for an instrument that names exactly one stage (`VTK`, `Koja
            ettepanek või pöördumine` → `Idee`);
          - a person's own choice — any stage, «Määramata» included — ends it
            for good, so a stage they cleared is never put back;
          - choosing another instrument takes back a stage this put there, and
            only that one.
         No sentence announces it: the chosen chip is the feedback, and «Hetkeseis
         valiti õigusakti järgi …» is retired (owner's decision of 2026-10-12). */
      var prefill = guidance.prefill || null;
      var checkedStageKey = function () {
        var checked = row.querySelector('input[name="stage"]:checked');
        return checked ? checked.getAttribute("data-stage-key") || "" : "";
      };
      var stageTouched = checkedStageKey() !== "";
      var stageChosenHere = null;

      var chosenKeys = function () {
        var keys = [];
        form.querySelectorAll('input[name="legal_instruments"]:checked').forEach(function (input) {
          var several = input.getAttribute("data-instrument-keys");
          var one = input.getAttribute("data-instrument-key");
          (several ? several.split(" ") : one ? [one] : []).forEach(function (key) {
            if (key) {
              keys.push(key);
            }
          });
        });
        return keys;
      };

      var typicalStages = function () {
        var chosen = chosenKeys();
        if (!chosen.length) {
          return null;
        }
        var typical = always.slice();
        for (var i = 0; i < chosen.length; i += 1) {
          var stages = byInstrument[chosen[i]];
          if (!stages) {
            return null;
          }
          typical = typical.concat(stages);
        }
        return typical;
      };

      var sync = function () {
        var typical = typicalStages();
        row.querySelectorAll("input[data-stage-key]").forEach(function (input) {
          var chip = input.closest(".chip");
          if (!chip) {
            return;
          }
          var key = input.getAttribute("data-stage-key");
          var dim = typical !== null && always.indexOf(key) === -1 && typical.indexOf(key) === -1;
          chip.classList.toggle("chip--atypical", dim);
          // The same fact in words, inside the explanation the radio is
          // described by — for a keyboard, a screen reader, and a chosen chip.
          var holder = chip.querySelector("[data-stage-atypical-note]");
          if (holder) {
            holder.textContent = dim ? note : "";
          }
        });
      };

      var chooseStage = function (key) {
        var target = key
          ? row.querySelector('input[name="stage"][data-stage-key="' + key + '"]')
          : row.querySelector('input[name="stage"][value=""]');
        if (target && !target.checked) {
          target.checked = true;
        }
      };

      /* `Pealkiri`, read on `Uus teema` only (docs/adr/0130, amendment of
         2026-12-24). The payload carries `bill_number` when it may be read —
         not on a refused save that already held a title — and a page reached
         by Back holds what was typed before, so it is left alone too. */
      var bills = reachedByHistory() ? null : guidance.bill_number || null;
      var title = bills ? form.querySelector('input[name="title"], textarea[name="title"]') : null;

      var applyPrefill = function () {
        if (!prefill || stageTouched) {
          return;
        }
        var keys = chosenKeys();
        var wanted = keys.length === 1 ? prefill[keys[0]] || null : null;
        if (!wanted && title && keys.length === 1 && bills[keys[0]] && titleHasBillNumber(title.value)) {
          wanted = bills[keys[0]];
        }
        var now = checkedStageKey();
        if (wanted && (now === "" || now === stageChosenHere)) {
          chooseStage(wanted);
          stageChosenHere = wanted;
        } else if (!wanted && stageChosenHere !== null && now === stageChosenHere) {
          chooseStage("");
          stageChosenHere = null;
        }
      };

      /* The instrument the title names, under the stage prefill's own rules:
         only while nobody has chosen one, and only its own choice is replaced
         or taken back when the title changes. */
      var instrumentTouched = chosenKeys().length > 0;
      var instrumentChosenHere = "";

      var readTitle = function () {
        if (!instrumentTouched) {
          var wanted = instrumentFromTitle(title.value);
          var current = chosenKeys();
          var ours = current.length ? current.join(" ") === instrumentChosenHere : true;
          var target = wanted
            ? form.querySelector('input[name="legal_instruments"][data-instrument-key="' + wanted + '"]')
            : form.querySelector('input[name="legal_instruments"][value=""]');
          if (ours && target && !target.checked) {
            target.checked = true;
            instrumentChosenHere = wanted;
            /* Everything that follows `Õigusakt` hears it, this row included. */
            target.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
        applyPrefill();
      };

      form.addEventListener("change", function (event) {
        if (event.target && event.target.name === "legal_instruments") {
          if (event.isTrusted) {
            /* A person chose, «Määramata» included. It is theirs from now. */
            instrumentTouched = true;
          }
          sync();
          applyPrefill();
        } else if (event.target && event.target.name === "stage" && event.isTrusted) {
          /* A person chose — a stage or «Määramata». It is theirs from now. */
          stageTouched = true;
          stageChosenHere = null;
        }
      });
      /* Pressing the chip the page has already chosen is a choice too, and a
         radio that is already on sends no `change` for it. */
      form.addEventListener("click", function (event) {
        if (!event.isTrusted || !event.target) {
          return;
        }
        if (event.target.name === "legal_instruments") {
          instrumentTouched = true;
        } else if (event.target.name === "stage") {
          stageTouched = true;
          stageChosenHere = null;
        }
      });
      sync();
      if (title) {
        title.addEventListener("input", readTitle);
        if (title.value) {
          /* «Uued eelnõud» opens this page with the draft's title in it. */
          readTitle();
        }
      }
    });
  }

  /* ---- «Seo olemasoleva teemaga» on Uus teema -------------------------------
   * Search the register by title, `Teemaviide` or keyword and choose a Teema
   * to link — including one the suggestions above never proposed
   * (docs/adr/0150 §3). Choosing adds a row with a hidden
   * `seo_teemaga_valitud` value and a × to take it back; nothing is linked
   * until the Teema is created, by `matter_create`, in one transaction.
   *
   *  - The block is rendered `hidden` and shown here: a search box inside the
   *    create form would submit the whole Teema on Enter without this, so
   *    Enter searches instead.
   *  - Results come from `related_materials:draft_picker` as HTML the server
   *    escaped; a chosen row is built from the page's own `<template>` and
   *    filled with `textContent`, never from a string.
   *  - The chosen ones are sent with each search so a result can be picked
   *    once; a stale answer is aborted rather than raced.
   *  - The chosen list is above the search box (owner's decision of
   *    2026-10-13), so a choice lands where it will stay and the query, the
   *    results and the focus below it are left alone.
   */
  function bindRelatedPicker(scope) {
    (scope || document).querySelectorAll("[data-related-picker]").forEach(function (block) {
      if (!once(block, "RelatedPicker")) {
        return;
      }
      var url = block.getAttribute("data-related-picker");
      var box = block.querySelector('input[type="search"]');
      var found = block.querySelector(".relpick__found");
      var chosen = block.querySelector("[data-related-chosen]");
      var template = block.querySelector("template[data-related-chosen-template]");
      if (!url || !box || !found || !chosen || !template || !window.fetch) {
        return;
      }
      block.hidden = false;

      var timer = null;
      var controller = null;
      var asked = null;

      var chosenIds = function () {
        return Array.prototype.map.call(
          chosen.querySelectorAll('input[name="seo_teemaga_valitud"]'),
          function (input) {
            return input.value;
          }
        );
      };

      var search = function () {
        var query = box.value.trim();
        if (query === asked) {
          return;
        }
        asked = query;
        if (controller) {
          controller.abort();
          controller = null;
        }
        if (!query) {
          found.innerHTML = "";
          return;
        }
        var params = new URLSearchParams();
        params.set("q", query);
        chosenIds().forEach(function (id) {
          params.append("seo_teemaga_valitud", id);
        });
        controller = new AbortController();
        fetch(url + "?" + params.toString(), {
          credentials: "same-origin",
          signal: controller.signal
        })
          .then(function (response) {
            if (signedOut(response)) {
              throw failedAs("sign-in");
            }
            return response.ok ? response.text() : "";
          })
          .then(function (html) {
            clearFailure(box, found);
            found.innerHTML = html;
          })
          .catch(function (error) {
            /* Aborted by a newer search, or offline: the box keeps its text. */
            if (error && error.failure) {
              found.innerHTML = "";
              showFailure(box, error.failure, "GET", null, found);
            }
          });
      };

      box.addEventListener("input", function () {
        window.clearTimeout(timer);
        timer = window.setTimeout(search, 300);
      });
      box.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          window.clearTimeout(timer);
          asked = null;
          search();
        }
      });

      found.addEventListener("click", function (event) {
        var button = event.target.closest("[data-related-pick]");
        if (!button) {
          return;
        }
        var id = button.getAttribute("data-related-pick");
        if (chosenIds().indexOf(id) === -1) {
          var row = template.content.firstElementChild.cloneNode(true);
          var title = button.getAttribute("data-related-title") || "";
          var reference = button.getAttribute("data-related-reference") || "";
          row.setAttribute("data-related-id", id);
          row.querySelector('input[name="seo_teemaga_valitud"]').value = id;
          var referenceNode = row.querySelector(".relpick__ref");
          if (reference) {
            referenceNode.textContent = reference;
          } else {
            referenceNode.remove();
          }
          row.querySelector(".relpick__title").textContent = title;
          row.querySelector("[data-related-remove]").setAttribute(
            "aria-label",
            "Eemalda valik: " + title
          );
          chosen.appendChild(row);
        }
        var result = button.closest("li");
        if (result) {
          result.remove();
        }
        /* The same query asked again searches again, leaving out what is now
           chosen — rather than finding the stale list it was answered with. */
        asked = null;
        box.focus();
      });

      chosen.addEventListener("click", function (event) {
        var remove = event.target.closest("[data-related-remove]");
        if (!remove) {
          return;
        }
        var row = remove.closest("li");
        if (row) {
          row.remove();
        }
        /* The next search may offer it again. */
        asked = null;
        box.focus();
      });
    });
  }

  /* ---- «Koja ettepanek või pöördumine» ------------------------------------
   * A Teema the Chamber starts itself has no `Saabus` (docs/adr/0151). Its
   * `Arvamuse tähtaeg` is optional and stays on the page (amendment of
   * 2026-10-13), so only the boxes marked `data-initiative-date` — `Saabus` —
   * are governed here. Since the owner's decision of 2026-10-12 the question
   * is `Õigusakt` itself, so the page reads the instrument radios
   * (`data-instrument-key`).
   *
   *  - `Uus teema` (`data-initiative-mode="clear"`): an initiative exactly when
   *    the instrument is «Koja ettepanek või pöördumine». `Saabus` is emptied
   *    and hidden, and what it held — the default today, or anything typed —
   *    comes back with another instrument. The deadline beside it is never
   *    touched. The server sets `Saabus` aside on its own; this is the page
   *    agreeing with it.
   *  - `Muuda teemat` (`"keep"`): the answer `initiative_after_edit` will give —
   *    changing the instrument to it marks, changing away from it unmarks,
   *    anything else keeps what the Matter holds (`data-initiative-held`). A
   *    date the Teema already holds stays on the page; only an empty box is
   *    hidden, and the note says why.
   *
   * With scripting off every box stays visible and the server's rule applies.
   */
  function proposalChosen(form, key) {
    var chosen = form.querySelectorAll('input[name="legal_instruments"]:checked');
    if (chosen.length !== 1 || chosen[0].getAttribute("data-instrument-keys")) {
      return false;
    }
    return chosen[0].getAttribute("data-instrument-key") === key;
  }

  /* `Uus teema` remembers, in this tab, the tokens of the forms it rendered
     (QA-COORD-01, docs/adr/0166 §2). The page is `no-store`, so browser Back
     fetches it again with a fresh `intake` token while Chrome restores what
     was typed — and the second Salvesta looked like a new form. On a page
     reached by Back or Forward, those earlier tokens are posted as
     `intake_earlier`, and the server recognises the Teema one of them created
     *under the same title*; a different title is a new Teema.

     `sessionStorage`, not `history.state`: calling `history.replaceState` on
     load makes Chromium drop the restored form state, which is the very
     restoration this answers. Without scripting or storage nothing is posted
     and the server's ten-minute window answers instead. */
  var SUBMITTED_INTAKE_KEY = "juristid.uusTeema.submittedIntake";

  function readSubmittedIntake() {
    try {
      var stored = JSON.parse(window.sessionStorage.getItem(SUBMITTED_INTAKE_KEY) || "[]");
      return Array.isArray(stored)
        ? stored.filter(function (token) {
            return typeof token === "string" && token;
          })
        : [];
    } catch (error) {
      return [];
    }
  }

  function reachedByHistory() {
    try {
      var entries = window.performance.getEntriesByType("navigation");
      return Boolean(entries && entries[0] && entries[0].type === "back_forward");
    } catch (error) {
      return false;
    }
  }

  function bindCreateFormHistory(scope) {
    (scope || document).querySelectorAll("[data-intake-earlier]").forEach(function (holder) {
      if (!once(holder, "IntakeEarlier")) {
        return;
      }
      var form = holder.closest("form");
      if (!form) {
        return;
      }
      var token = function () {
        var field = form.querySelector('input[name="intake"]');
        return field ? field.value : "";
      };
      /* Added to what the form *sends*, never to the form itself: Chromium
         puts the typed values back after the document is rebuilt, and an
         extra control in the form makes it drop that restoration altogether
         (measured in e2e/test_qa_audit_back_resubmit.py). `formdata` fires
         as the submission is built, after every `submit` handler. */
      if (reachedByHistory()) {
        var current = token();
        var earlierTokens = readSubmittedIntake()
          .filter(function (earlier) {
            return earlier !== current;
          })
          .slice(-20);
        form.addEventListener("formdata", function (event) {
          earlierTokens.forEach(function (earlier) {
            event.formData.append("intake_earlier", earlier);
          });
        });
      }
      /* Every token this tab rendered, remembered on load. One that was never
         submitted names no Teema, so posting it later is harmless. */
      var rendered = token();
      if (rendered) {
        try {
          var list = readSubmittedIntake().filter(function (earlier) {
            return earlier !== rendered;
          });
          list.push(rendered);
          window.sessionStorage.setItem(SUBMITTED_INTAKE_KEY, JSON.stringify(list.slice(-20)));
        } catch (error) {
          /* No storage: the server's time window answers instead. */
        }
      }
    });
  }

  function bindInitiative(scope) {
    (scope || document).querySelectorAll("[data-initiative-mode]").forEach(function (row) {
      if (!once(row, "Initiative")) {
        return;
      }
      var form = row.closest("form");
      var key = row.getAttribute("data-initiative-instrument");
      if (!form || !key) {
        return;
      }
      var mode = row.getAttribute("data-initiative-mode") || "clear";
      var held = row.getAttribute("data-initiative-held") === "true";
      var heldInstrument = row.getAttribute("data-initiative-held-instrument") === "true";
      var note = row.querySelector("[data-initiative-note]");
      var fields = form.querySelectorAll("[data-initiative-date]");
      var stash = new Map();

      var initiative = function () {
        var now = proposalChosen(form, key);
        if (now && !heldInstrument) {
          return true;
        }
        if (heldInstrument && !now) {
          return false;
        }
        return held;
      };

      var sync = function () {
        var on = initiative();
        fields.forEach(function (field) {
          var input = field.querySelector("input[name]");
          if (!input) {
            return;
          }
          if (on) {
            if (mode === "clear") {
              if (!stash.has(input)) {
                stash.set(input, input.value);
              }
              input.value = "";
              field.hidden = true;
            } else {
              field.hidden = !input.value.trim();
            }
          } else {
            if (stash.has(input)) {
              if (!input.value) {
                input.value = stash.get(input);
              }
              stash.delete(input);
            }
            field.hidden = false;
          }
        });
        if (mode !== "clear") {
          row.hidden = !on;
          if (note) {
            note.hidden = !on;
          }
        }
      };

      form.addEventListener("change", function (event) {
        if (event.target && event.target.name === "legal_instruments") {
          sync();
        }
      });
      sync();
    });
  }

  /* ---- «Märgi saadetud Koja arvamuseks» on Uus teema -----------------------
   * The already-sent Chamber proposal, recorded in the same save (owner's
   * decision of 2026-10-12, docs/adr/0151 amendment).
   *
   *  - Offered only while `Õigusakt` is «Koja ettepanek või pöördumine» *and*
   *    `Failid` holds at least one file: held after a refusal, staged, or still
   *    in the browser's input. The three lists are rebuilt wholesale by their
   *    owners, so the count is re-read whenever anything inside the file area
   *    changes rather than tracked.
   *  - When it stops applying — another instrument, the last file removed —
   *    the tick is cleared and the section disabled, so nothing hidden is
   *    posted. Choosing the instrument and a file again offers it unticked.
   *  - Ticked, `Saadetud` and `Adressaat` open under it.
   *
   * The server refuses the fast path on any other instrument and without a
   * file; this only decides what the page offers.
   */
  function bindSentProposal(scope) {
    (scope || document).querySelectorAll("[data-sent-proposal]").forEach(function (section) {
      if (!once(section, "SentProposal")) {
        return;
      }
      var form = section.closest("form");
      var key = section.getAttribute("data-initiative-instrument");
      var box = section.querySelector("input[data-sent-fast-toggle]");
      var fields = section.querySelector("[data-sent-proposal-fields]");
      var zone = form ? form.querySelector("[data-upload-zone]") : null;
      if (!form || !key || !box || !fields) {
        return;
      }
      var controls = function () {
        return section.querySelectorAll("input, select, textarea, button");
      };

      var hasFiles = function () {
        if (!zone) {
          return false;
        }
        var listed = zone.querySelectorAll(
          "#hoitud-failid .dropzone__file, #intake-failid .dropzone__file, #valitud-failid .dropzone__file"
        ).length;
        var input = zone.querySelector('input[type="file"][name="files"]');
        return listed > 0 || Boolean(input && input.files && input.files.length);
      };

      var sync = function () {
        var offered = proposalChosen(form, key) && hasFiles();
        if (!offered && box.checked) {
          box.checked = false;
        }
        section.hidden = !offered;
        controls().forEach(function (control) {
          control.disabled = !offered;
        });
        fields.hidden = !(offered && box.checked);
      };

      form.addEventListener("change", function (event) {
        if (event.target && (event.target.name === "legal_instruments" || event.target === box)) {
          sync();
        } else if (event.target && event.target.name === "files") {
          sync();
        }
      });
      if (zone && window.MutationObserver) {
        new MutationObserver(sync).observe(zone, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ["hidden"],
        });
      }
      sync();
    });
  }

  /* ---- A primary action that says whether it can do anything --------------
   * "Loo teema" reads inactive until there is a title, and it stays a working
   * button: pressing it anyway produces the server's refusal beside the field
   * rather than a control that does nothing and explains nothing.
   *
   * A data attribute, not `aria-disabled`. That attribute makes the claim this
   * one deliberately does not — a screen reader announces the button as
   * unavailable and a browser driver refuses to click it, which is exactly the
   * behaviour the flat fill is *not* meant to have.
   */
  function bindRequiredAction(scope) {
    (scope || document).querySelectorAll("button[data-needs]").forEach(function (button) {
      if (!once(button, "RequiredAction")) {
        return;
      }
      var field = document.getElementById(button.getAttribute("data-needs"));
      if (!field) {
        return;
      }
      var sync = function () {
        var ready = field.value.trim() !== "";
        button.setAttribute("data-inactive", ready ? "false" : "true");
      };
      field.addEventListener("input", sync);
      sync();
    });
  }

  /* ---- «Kasuta» on Dokumendist leitud --------------------------------------
   * A suggestion the person chooses is written into the real form control
   * beside it — the title box, the deadline box, the Menetlusliik radio, a
   * Valdkond or Kellelt checkbox — and nothing else. The control is what is
   * submitted and validated, exactly as it is when typed.
   *
   * **And a second press takes it back out.** «Kasuta» was apply-only: once it
   * had been pressed it stayed blue for the rest of the session whatever
   * happened to the field, and there was no way to say «actually, not that one»
   * except by clearing the control by hand and leaving the button lying about
   * it. It is now a two-state control — `Kasuta` / `Kasutusel`, `aria-pressed`
   * either way — and withdrawing one restores exactly what the field held
   * before that suggestion went in (docs/adr/0064, amended 2026-09-12).
   *
   * Progressive enhancement: with scripting off the suggestion and its evidence
   * are still on the page and the value is still typed by hand. A checkbox
   * group may be rendered in two places (the frequent chips and the long tail
   * behind «Vali nimekirjast»), so a value is looked up by name and by the
   * `_other` twin (app/matters/organisation_fields.py).
   */
  function bindSuggestionUse(scope) {
    (scope || document).querySelectorAll("[data-suggest-for]").forEach(function (button) {
      var form = button.closest("form");
      if (!form) {
        return;
      }
      var name = button.getAttribute("data-suggest-for");
      /* Bound once per button, but synced every time. The poller replaces the
         whole panel, so the buttons after a swap are new elements that have to
         be told what the form already knows — and that is also what restores
         the choices after a refused save, from the hidden field. */
      syncSuggestionButtons(form, name);
      /* Reached through the button rather than by looking for forms inside
         `scope`, and that is the whole reason it is here. The panel arrives as
         a fragment *inside* the form, so a swap's scope contains no `<form>` at
         all — and on the first page load the panel holds no suggestions yet, so
         a scan at `DOMContentLoaded` finds none either. Attached from the
         button, the watch exists exactly when there is something to watch. */
      watchSuggestionEdits(form);
      if (!once(button, "SuggestionUse")) {
        return;
      }
      var value = button.getAttribute("data-suggest-value") || "";
      button.addEventListener("click", function () {
        if (suggestionIsChosen(form, name, value)) {
          suggestionWithdraw(form, name, value);
          return;
        }
        /* Recorded before it is written, so the baseline is what the person had
           and not what this is about to put there. */
        suggestionAdopt(form, name, [value]);
        var controls = suggestionControls(form, name);
        var target = suggestionIsMulti(controls)
          ? suggestionTick(controls, value)
          : writeSuggestionValue(controls, [value]);
        if (target && target.focus) {
          target.focus({ preventScroll: false });
        }
      });
    });
  }

  /* The person's own edits, watched once per form rather than once per control:
     the controls a suggestion writes into are re-rendered by other parts of
     this file, and a listener on the form survives that. Capture phase and
     `isTrusted`, so the synthetic events the writes above dispatch are not
     mistaken for somebody typing.

     Generously, like the intake island's own `markTouched`: any real
     interaction anywhere inside the field counts — a chip, its label, the date
     picker's own day button — because being wrong in this direction costs a
     blue button going quiet, and being wrong in the other direction is the page
     insisting somebody chose a value they have since typed over.

     A click on «Kasuta» is not an edit of the field it writes into, so it is
     excluded: otherwise the press would release the state that same press just
     set. */
  function watchSuggestionEdits(form) {
    if (once(form, "SuggestionEdits")) {
      var watch = function (event) {
        if (!event.isTrusted || !event.target.closest) {
          return;
        }
        if (event.target.closest("[data-suggest-for]")) {
          return;
        }
        var within = event.target.closest(".field, fieldset");
        if (!within) {
          return;
        }
        Object.keys(suggestionStore(form).chosen).forEach(function (name) {
          if (within.querySelector('[name="' + name + '"], [name="' + name + '_other"]')) {
            suggestionRelease(form, name);
          }
        });
      };
      ["input", "change", "click"].forEach(function (type) {
        form.addEventListener(type, watch, true);
      });
    }
  }

  /* ---- The persona popover -----------------------------------------------
   * The pill on the bar opens the same list the full page shows, so somebody
   * comparing two colleagues' queues stays on the queue instead of making a
   * round trip through /konto/kasutaja/ (Vali kasutaja brief 19).
   *
   * Progressive enhancement, as everything in this file is. With scripting off
   * the pill is a `<button type="button">` that does nothing and the popover is
   * `hidden` — so the full page stays the way to switch, which is why it stays
   * on the bar as a real route rather than being replaced by this.
   *
   * The options are real submit buttons in real forms, and they keep those
   * semantics: no `role="menuitem"`, which would replace what the element is
   * with a claim about a widget this is not. What is added here is the part
   * native buttons in a popup do not get for free — arrow keys between them,
   * Escape to close, a click outside to close, and focus put back on the pill
   * when it does (Vali kasutaja brief 26).
   */
  function bindPersonaMenu(scope) {
    (scope || document).querySelectorAll("[data-persona-trigger]").forEach(function (pill) {
      if (!once(pill, "PersonaMenu")) {
        return;
      }
      var menu = document.getElementById(pill.getAttribute("aria-controls"));
      if (!menu) {
        return;
      }

      var options = function () {
        return Array.prototype.slice.call(menu.querySelectorAll("[data-persona-option]"));
      };

      var isOpen = function () {
        return pill.getAttribute("aria-expanded") === "true";
      };

      /* `hidden` as well as the attribute, because the popover has to be out of
         the accessibility tree when it is shut — a `display: none` alone would
         do it, but then the state lives in a stylesheet and the attribute is a
         second copy of it that can drift. */
      var open = function (focusFirst) {
        pill.setAttribute("aria-expanded", "true");
        menu.hidden = false;
        if (focusFirst) {
          var first = options()[0];
          if (first) {
            first.focus();
          }
        }
      };

      var close = function (restoreFocus) {
        if (!isOpen()) {
          return;
        }
        pill.setAttribute("aria-expanded", "false");
        menu.hidden = true;
        if (restoreFocus) {
          pill.focus();
        }
      };

      var step = function (from, delta) {
        var all = options();
        if (!all.length) {
          return;
        }
        var index = all.indexOf(from);
        /* Wraps. A list of four names is short enough that running off the end
           and stopping feels like the key did not work. */
        var next = index < 0 ? (delta > 0 ? 0 : all.length - 1) : (index + delta + all.length) % all.length;
        all[next].focus();
      };

      pill.addEventListener("click", function () {
        if (isOpen()) {
          close(false);
        } else {
          open(false);
        }
      });

      /* Enter and Space already activate a button and reach the click handler
         above. The arrows are the addition: they open the popover *and* land on
         the first choice, which is what makes it operable without a pointer. */
      pill.addEventListener("keydown", function (event) {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          if (!isOpen()) {
            open(false);
          }
          var all = options();
          if (all.length) {
            all[event.key === "ArrowDown" ? 0 : all.length - 1].focus();
          }
        } else if (event.key === "Escape") {
          close(false);
        }
      });

      menu.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          event.preventDefault();
          close(true);
          return;
        }
        var option = event.target.closest ? event.target.closest("[data-persona-option]") : null;
        if (!option) {
          return;
        }
        if (event.key === "ArrowDown") {
          event.preventDefault();
          step(option, 1);
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          step(option, -1);
        } else if (event.key === "Home") {
          event.preventDefault();
          step(null, 1);
        } else if (event.key === "End") {
          event.preventDefault();
          step(null, -1);
        }
      });

      /* Tabbing out of the popover closes it, without stealing the focus the
         person was moving towards. `focusout` fires before the new element is
         focused, so the check is deferred by a frame — `relatedTarget` is
         `null` in a few browsers here and asking the document afterwards is the
         answer that is always right. */
      menu.addEventListener("focusout", function () {
        window.setTimeout(function () {
          var active = document.activeElement;
          if (!menu.contains(active) && active !== pill) {
            close(false);
          }
        }, 0);
      });
    });
  }

  /* One listener for every popover on the page rather than one per pill, so a
     surface that arrives through HTMX cannot leave a second copy behind. */
  document.addEventListener("click", function (event) {
    document.querySelectorAll("[data-persona-trigger]").forEach(function (pill) {
      if (pill.getAttribute("aria-expanded") !== "true") {
        return;
      }
      var menu = document.getElementById(pill.getAttribute("aria-controls"));
      var inside = pill.contains(event.target) || (menu && menu.contains(event.target));
      if (!inside) {
        pill.setAttribute("aria-expanded", "false");
        if (menu) {
          menu.hidden = true;
        }
      }
    });
  });

  /* ---- Live suggestions under the header search --------------------------
   * The compact field already submitted to the full results page, and still
   * does. This is a shortcut past that page for the case it is nearly always
   * used for — "open that file" — and it is bound onto the existing form
   * rather than replacing it: without this script, or before it runs, or after
   * the endpoint fails, typing and pressing Enter goes exactly where it always
   * went (master specification 17.7).
   *
   * Nothing here decides what may be seen. The endpoint runs the same
   * authorized, ranked search the results page runs, five rows of it, and this
   * function renders whatever comes back. There is no filtering in the browser
   * to get wrong (app/search/views.py).
   *
   * No loading indicator, deliberately. The panel keeps the previous answer
   * while the next one is on its way, so there is never a blank to wait
   * through — and a spinner blinking on and off under a header field on every
   * third keystroke is the noise the design asked to avoid.
   */
  var SUGGEST_MIN_CHARACTERS = 2;
  var SUGGEST_DEBOUNCE_MS = 200;

  function bindLiveSearch(scope) {
    (scope || document).querySelectorAll("form[data-live-search]").forEach(function (form) {
      if (!once(form, "LiveSearch")) {
        return;
      }
      var input = form.querySelector(".searchfield__input");
      var panel = form.querySelector(".searchfield__results");
      var status = form.querySelector("[role=status]");
      var endpoint = form.getAttribute("data-live-search");
      /* No fetch means no suggestions and an untouched form, which is the
         correct outcome rather than a degraded one. */
      if (!input || !panel || !panel.id || !endpoint || typeof window.fetch !== "function") {
        return;
      }

      /* Announced only now that the behaviour exists. Writing these into the
         template would describe a listbox that nothing can open. */
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-autocomplete", "list");
      input.setAttribute("aria-expanded", "false");
      input.setAttribute("aria-controls", panel.id);
      panel.setAttribute("role", "listbox");
      panel.setAttribute("aria-label", "Otsingusoovitused");

      var options = [];
      var active = -1;
      /* The stale-response guard. Every request takes the next number, and only
         a response still holding the current one may reach the page. The abort
         below usually stops a superseded request before it resolves; a response
         already parsed when the abort lands would otherwise arrive after a
         newer one and overwrite it — "maks" replacing "maksud". */
      var version = 0;
      var inFlight = null;
      var timer = null;

      function announce(text) {
        if (status) {
          status.textContent = text;
        }
      }

      function close() {
        panel.hidden = true;
        panel.textContent = "";
        options = [];
        active = -1;
        input.setAttribute("aria-expanded", "false");
        input.removeAttribute("aria-activedescendant");
      }

      function setActive(index) {
        if (active >= 0 && options[active]) {
          options[active].setAttribute("aria-selected", "false");
          options[active].classList.remove("is-active");
        }
        active = index;
        if (active >= 0 && options[active]) {
          var option = options[active];
          option.setAttribute("aria-selected", "true");
          option.classList.add("is-active");
          /* What the field is pointing at, without moving focus out of it —
             which is what lets somebody keep typing while a row is selected. */
          input.setAttribute("aria-activedescendant", option.id);
          if (option.scrollIntoView) {
            option.scrollIntoView({ block: "nearest" });
          }
        } else {
          input.removeAttribute("aria-activedescendant");
        }
      }

      function makeOption(id, href, modifier) {
        var option = document.createElement("a");
        option.className = "searchfield__option" + (modifier ? " " + modifier : "");
        option.id = id;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        /* Reachable by the arrows and by the pointer, never by Tab: a listbox
           is one stop, and five extra tab stops under the header would be a
           worse keyboard than the one this replaces. */
        option.setAttribute("tabindex", "-1");
        option.href = href;
        return option;
      }

      function render(payload) {
        panel.textContent = "";
        options = [];
        active = -1;
        input.removeAttribute("aria-activedescendant");

        var apps = payload.app || [];
        var results = payload.results || [];
        if (apps.length && results.length) {
          var teemad = document.createElement("p");
          teemad.className = "searchfield__group";
          teemad.setAttribute("role", "presentation");
          teemad.textContent = "Teemad";
          panel.appendChild(teemad);
        }
        results.forEach(function (result, index) {
          var option = makeOption(panel.id + "-" + index, result.url, "");
          var title = document.createElement("span");
          title.className = "searchfield__optiontitle";
          /* textContent throughout. Nothing the server sends is ever parsed as
             markup here, so a Matter titled with a tag stays a title. */
          title.textContent = result.title;
          option.appendChild(title);
          if (result.context) {
            var context = document.createElement("span");
            context.className = "searchfield__optionmeta";
            context.textContent = result.context;
            option.appendChild(context);
          }
          panel.appendChild(option);
          options.push(option);
        });

        /* The app's own pages and settings as «Rakendus» (owner, 2026-11-23),
           below the Teemad (22.12.2026). A row with an action is not a page: «Hele või tume
           vaade» carries `data-theme-toggle`, which theme.js answers. */
        if (apps.length) {
          var head = document.createElement("p");
          head.className = "searchfield__group";
          head.setAttribute("role", "presentation");
          head.textContent = "Rakendus";
          panel.appendChild(head);
        }
        apps.forEach(function (result, index) {
          var option = makeOption(
            panel.id + "-app-" + index,
            result.action ? "#" : result.url,
            "searchfield__option--app"
          );
          if (result.action === "theme") {
            option.setAttribute("data-theme-toggle", "");
            option.setAttribute("data-search-action", "theme");
          }
          var title = document.createElement("span");
          title.className = "searchfield__optiontitle";
          title.textContent = result.title;
          option.appendChild(title);
          if (result.context) {
            var context = document.createElement("span");
            context.className = "searchfield__optionmeta";
            context.textContent = result.context;
            option.appendChild(context);
          }
          panel.appendChild(option);
          options.push(option);
        });

        if (!results.length && !apps.length) {
          var empty = document.createElement("p");
          empty.className = "searchfield__empty";
          /* An option rather than loose text, because the only valid child of a
             listbox is an option — and a disabled one, because there is nothing
             here to choose. The arrows skip it: it is never pushed onto
             `options`. */
          empty.setAttribute("role", "option");
          empty.setAttribute("aria-disabled", "true");
          empty.setAttribute("aria-selected", "false");
          empty.textContent = "Tulemusi ei leitud";
          panel.appendChild(empty);
        } else if (payload.has_more && payload.all_url) {
          /* The corpus is wider than this list: the full page also answers with
             entries, sent opinions and pages of annexes. One row leading to it,
             rather than a second search built into the header. */
          var all = makeOption(panel.id + "-koik", payload.all_url, "searchfield__option--all");
          all.textContent = "Vaata kõiki tulemusi";
          panel.appendChild(all);
          options.push(all);
        }

        panel.hidden = false;
        input.setAttribute("aria-expanded", "true");
        var count = results.length + apps.length;
        if (!count) {
          announce("Tulemusi ei leitud");
        } else if (count === 1) {
          announce("1 soovitus");
        } else {
          announce(count + " soovitust");
        }
      }

      function abortInFlight() {
        if (inFlight) {
          inFlight.abort();
          inFlight = null;
        }
      }

      function request(term) {
        var token = ++version;
        abortInFlight();
        var controller = typeof AbortController === "function" ? new AbortController() : null;
        inFlight = controller;
        window
          .fetch(endpoint + "?q=" + encodeURIComponent(term), {
            credentials: "same-origin",
            headers: { Accept: "application/json" },
            signal: controller ? controller.signal : undefined,
          })
          .then(function (response) {
            /* A redirect to the sign-in page arrives here as an HTML 200, and a
               refusal as a 4xx. Neither is a result set, and both mean the same
               thing to this control: leave the form alone. */
            var type = response.headers.get("content-type") || "";
            if (!response.ok || type.indexOf("application/json") < 0) {
              throw new Error("otsingusoovitusi ei saadud");
            }
            return response.json();
          })
          .then(function (payload) {
            if (token !== version) {
              return;
            }
            render(payload);
          })
          .catch(function () {
            if (token !== version) {
              return;
            }
            /* The suggestions go away; the form does not. Enter still reaches
               the full results page. */
            close();
            announce("");
          });
      }

      function schedule() {
        window.clearTimeout(timer);
        var term = input.value.replace(/\s+/g, " ").trim();
        if (term.replace(/\s+/g, "").length < SUGGEST_MIN_CHARACTERS) {
          /* Below the threshold nothing is asked at all, and anything already
             asked stops counting — otherwise deleting back to one character
             would leave the last answer sitting under an all-but-empty field. */
          version += 1;
          abortInFlight();
          close();
          announce("");
          return;
        }
        timer = window.setTimeout(function () {
          request(term);
        }, SUGGEST_DEBOUNCE_MS);
      }

      input.addEventListener("input", schedule);

      input.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          if (!panel.hidden) {
            /* Only when there is something to close, so Escape keeps its
               ordinary meaning for the field the rest of the time. */
            event.preventDefault();
            event.stopPropagation();
            close();
            announce("");
            input.focus();
          }
          return;
        }
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          if (panel.hidden || !options.length) {
            return;
          }
          event.preventDefault();
          var delta = event.key === "ArrowDown" ? 1 : -1;
          setActive(
            active < 0
              ? delta > 0
                ? 0
                : options.length - 1
              : (active + delta + options.length) % options.length
          );
          return;
        }
        if (event.key === "Enter") {
          /* Only when a row is selected. With nothing selected this is the
             ordinary submit, and the ordinary submit is the fallback. */
          if (!panel.hidden && active >= 0 && options[active]) {
            event.preventDefault();
            if (options[active].hasAttribute("data-search-action")) {
              /* An action, not a page: theme.js hears the click. */
              options[active].click();
              close();
              return;
            }
            var target = options[active].href;
            close();
            window.location.assign(target);
          }
          return;
        }
        if (event.key === "Tab") {
          close();
        }
      });

      /* Keeps the focus in the field while a row is being clicked. Without this
         the blur below fires first, the panel is gone before the click lands,
         and the row cannot be clicked at all. */
      panel.addEventListener("mousedown", function (event) {
        event.preventDefault();
      });

      /* A clicked action row does its act where the reader is: no navigation
         to «#», and the list closes. The click still bubbles to theme.js. */
      panel.addEventListener("click", function (event) {
        var row = event.target && event.target.closest ? event.target.closest("[data-search-action]") : null;
        if (row) {
          event.preventDefault();
          window.setTimeout(close, 0);
        }
      });

      input.addEventListener("blur", function () {
        window.setTimeout(function () {
          if (!form.contains(document.activeElement)) {
            close();
          }
        }, 0);
      });

      document.addEventListener("click", function (event) {
        if (!form.contains(event.target)) {
          close();
        }
      });

      form.addEventListener("submit", close);
    });
  }

  /* ---- Teema käik: rows open independently ------------------------------
   * Every row renders closed, as its one line, and the button laid over that
   * line opens it. Any number of rows may be open at once, so files in several
   * rows can be compared side by side (owner 2026-12-18; docs/adr/0074 §14,
   * amended again). Nothing is remembered: a fresh page draws every row closed.
   * The state is the row's `uxtl__item--open` and its toggle's
   * `aria-expanded`, always set together, here and nowhere else — the
   * stylesheet reads the class, assistive technology reads the attribute.
   *
   * Three things open a row besides a click, because a closed row hides
   * everything but its line:
   *
   *   - the row a link points at — `#sissekanne-…` is what a search hit for an
   *     entry scrolls to, and landing on a closed row would show no text;
   *   - a row holding a form: a refused `+ Lisa fail` re-renders the whole
   *     column with the picker and its error inside one row, and a draft
   *     carried across a swap (docs/adr/0107) lands in a row drawn closed;
   *   - a row that was open when the column was re-rendered around it, so a
   *     file just added to a row is still in view when the answer lands.
   *
   * A row's own toggle may close it even when it holds a form — the form
   * stays in the page, only hidden. */
  var KAIK_OPEN = "uxtl__item--open";
  var kaikCarried = null;

  function setKaikRow(row, open) {
    row.classList.toggle(KAIK_OPEN, open);
    var toggle = row.querySelector(".uxtl__toggle");
    if (toggle) {
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    }
  }

  function kaikHoldsInput(row) {
    return !!row.querySelector("form.uxtl__editform, details[open]:not(.uxtl__remove)");
  }

  /* Opening or closing a row changes only that row, so the pressed line never
   * moves; the scroll correction stays for the case where something above it
   * re-laid out in the same frame. */
  function openKaikRow(row, open) {
    var toggle = row.querySelector(".uxtl__toggle");
    var before = toggle ? toggle.getBoundingClientRect().top : 0;
    setKaikRow(row, open);
    if (toggle && toggle.getClientRects().length) {
      var moved = toggle.getBoundingClientRect().top - before;
      if (moved) {
        window.scrollBy(0, moved);
      }
    }
  }

  document.addEventListener("click", function (event) {
    var toggle = event.target && event.target.closest ? event.target.closest(".uxtl__toggle") : null;
    var row = toggle ? toggle.closest("article.uxtl__item") : null;
    if (row) {
      openKaikRow(row, !row.classList.contains(KAIK_OPEN));
    }
  });

  /* ---- «Here it is»: the row a save wrote, or a link opened ---------------
   * The server marks the rows its answer to a successful save wrote
   * (`data-salvestatud`, `app.matters.timeline_links.saved_row_keys`) — the
   * column's rows, or the one row a `Muuda` corrected in place; a refusal
   * marks nothing, so nothing lights up for a save that did not happen. The
   * mark is read once and taken off, and the row carries a quiet panel for a
   * couple of seconds. Focus is not moved and the page is not scrolled — the
   * focus rule below already decides where a save leaves the keyboard — and
   * the row's accordion state is the one `syncKaik` gave it. */
  var KAIK_SAVED = "uxtl__item--saved";
  var KAIK_SAVED_MS = 2400;

  function flashKaikRow(row) {
    row.classList.add(KAIK_SAVED);
    window.setTimeout(function () {
      row.classList.remove(KAIK_SAVED);
    }, KAIK_SAVED_MS);
  }

  function flashSavedRows(scope) {
    var root = scope && scope.querySelectorAll ? scope : document;
    /* On the row itself after a column save; on the row's own correction
       element after an in-place `Muuda` (`_row_saved`), which is inside it. */
    root.querySelectorAll("[data-salvestatud]").forEach(function (marked) {
      marked.removeAttribute("data-salvestatud");
      var row = marked.closest ? marked.closest("article.uxtl__item") : null;
      if (row) {
        flashKaikRow(row);
      }
    });
  }

  document.body.addEventListener("htmx:afterSettle", function () {
    safeInit("flashSavedRows", function () {
      flashSavedRows(document);
    });
  });

  function openKaikTarget() {
    var id = window.location.hash.slice(1);
    var node = null;
    if (id) {
      try {
        node = document.getElementById(decodeURIComponent(id));
      } catch (error) {
        node = null;
      }
    }
    /* A period itself (`#etapp-…`, «N tegevust» under a phase of Menetluse
       kulg, owner 2026-11-23): opened and brought into view. */
    if (node && node.tagName === "DETAILS" && node.hasAttribute("data-kaik-etapp")) {
      node.open = true;
      node.scrollIntoView({ block: "start" });
      return;
    }
    var row = node && node.closest ? node.closest("article.uxtl__item") : null;
    if (row) {
      revealKaikPeriod(row);
      /* A historical OneNote row is a native disclosure: a link to it opens it. */
      var history = row.querySelector("details.uxtl__hist");
      if (history) {
        history.open = true;
      }
    }
    if (row && !row.classList.contains(KAIK_OPEN)) {
      openKaikRow(row, true);
    }
    /* A row's own link (`?kirje=`, «Kopeeri link») — shown, as a save is. */
    var linked = (new URLSearchParams(window.location.search).get("kirje") || "").toLowerCase();
    if (row && linked && linked === (row.getAttribute("data-kaik-rida") || "").toLowerCase()) {
      flashKaikRow(row);
    }
  }

  /* ---- Teema käik: Hetkeseis periods (docs/adr/0131 §7) ------------------
   * Each period is a native `<details>`: the current one renders open, earlier
   * ones closed, and any number may be open at once — nothing here closes one
   * because another opened. Two things this adds:
   *
   *   - a row that has to be seen — a link's target, a row holding a form —
   *     opens the period it sits in first, or it would open out of sight;
   *   - a column re-rendered around a save keeps each period as the person
   *     left it, open or closed, keyed by the period, like the rows above. */
  var etappCarried = null;

  function revealKaikPeriod(node) {
    var period = node && node.closest ? node.closest("details.kaikstage") : null;
    if (period && !period.open) {
      period.open = true;
    }
  }

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail || {};
    var target = detail.target;
    if (!target || !target.querySelectorAll) {
      return;
    }
    var states = {};
    var any = false;
    target.querySelectorAll("details.kaikstage[data-kaik-etapp]").forEach(function (period) {
      states[period.getAttribute("data-kaik-etapp")] = {
        open: period.open,
        current: period.classList.contains("kaikstage--current")
      };
      any = true;
    });
    etappCarried = any ? { xhr: detail.xhr, states: states } : null;
  });

  function syncKaikPeriods(detail) {
    var carried = etappCarried && detail && etappCarried.xhr === detail.xhr ? etappCarried.states : {};
    if (detail) {
      etappCarried = null;
    }
    document.querySelectorAll("details.kaikstage[data-kaik-etapp]").forEach(function (period) {
      var key = period.getAttribute("data-kaik-etapp");
      var before = Object.prototype.hasOwnProperty.call(carried, key) ? carried[key] : null;
      /* Only a period whose standing did not change keeps the reader's choice:
         the period a save just ended renders closed, and the one it began
         renders open, exactly as the server drew them. */
      if (before && before.current === period.classList.contains("kaikstage--current")) {
        period.open = before.open;
      }
    });
    document.querySelectorAll("article.uxtl__item").forEach(function (row) {
      if (kaikHoldsInput(row)) {
        revealKaikPeriod(row);
      }
    });
  }

  /* Which rows were open, taken before a swap that replaces rows: the column
   * (`#teema-vaade`) after a removal, a refused or accepted `+ Lisa fail`, or
   * any other save. Keyed by the request, like the drafts above, so a
   * response that was never swapped cannot reopen anything later. */
  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail || {};
    var target = detail.target;
    if (!target || !target.querySelectorAll) {
      return;
    }
    var open = Array.prototype.map.call(target.querySelectorAll("article." + KAIK_OPEN), function (row) {
      return row.getAttribute("data-kaik-rida");
    });
    kaikCarried = open.length ? { xhr: detail.xhr, keys: open } : null;
  });

  function syncKaik(detail) {
    var carried = kaikCarried && detail && kaikCarried.xhr === detail.xhr ? kaikCarried.keys : [];
    if (detail) {
      kaikCarried = null;
    }
    document.querySelectorAll("article.uxtl__item").forEach(function (row) {
      var open =
        row.classList.contains(KAIK_OPEN) ||
        kaikHoldsInput(row) ||
        carried.indexOf(row.getAttribute("data-kaik-rida")) !== -1;
      setKaikRow(row, open);
    });
  }

  window.addEventListener("hashchange", openKaikTarget);
  /* «N tegevust» clicked again while the hash already names it: still opened. */
  document.addEventListener("click", function (event) {
    var link = event.target && event.target.closest ? event.target.closest("[data-open-etapp]") : null;
    if (link && window.location.hash === "#" + link.getAttribute("data-open-etapp")) {
      openKaikTarget();
    }
  });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    safeInit("syncKaik", function () {
      syncKaik(event.detail || {});
    });
    safeInit("syncKaikPeriods", function () {
      syncKaikPeriods(event.detail || {});
    });
  });

  /* Each binder starts on its own (`safeInit`), in the order they always ran:
     one that throws is logged and the rest still bind. */
  function startEach(binders, scope) {
    binders.forEach(function (binder) {
      safeInit(binder.name, function () {
        binder(scope);
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    safeInit("syncKaik", function () {
      syncKaik(null);
    });
    safeInit("syncKaikPeriods", function () {
      syncKaikPeriods(null);
    });
    safeInit("openKaikTarget", openKaikTarget);
    startEach(
      [
        bind,
        bindLiveSearch,
        bindPeriodFields,
        bindDatePickers,
        bindExclusiveName,
        bindOrganisationPickers,
        bindChipCounts,
        bindStageHelp,
        bindSeisHelp,
        bindStageGuidance,
        bindRelatedPicker,
        bindCreateFormHistory,
        bindInitiative,
        bindSentProposal,
        bindRequiredAction,
        bindSuggestionUse,
        bindPersonaMenu,
      ],
      document,
    );
    safeInit("focusFragmentTarget", focusFragmentTarget);
  });

  /* HTMX replaces whole surfaces, so re-bind inside whatever just arrived.
     Binding is idempotent, so a swap that returns elements which were already
     bound costs nothing and duplicates nothing. */
  document.body.addEventListener("htmx:afterSwap", function (event) {
    var target = event.target;
    safeInit("bind", function () {
      bind(target);
    });
    startEach(
      [
        bindPeriodFields,
        bindDatePickers,
        bindExclusiveName,
        bindOrganisationPickers,
        bindChipCounts,
        bindStageHelp,
        bindSeisHelp,
        bindStageGuidance,
        bindRequiredAction,
        bindSuggestionUse,
        bindPersonaMenu,
      ],
      target.querySelector ? target : document,
    );
  });

  /* The Teemad register's word, carried by its controls at once (QA-02 review
     A2). The status tabs and «Täpsem otsing»'s hidden `q` are refreshed out of
     band by each live-search answer (QA01-N4), but until that answer arrives
     they still hold the previous word: a tab or «Filtreeri» pressed within the
     250 ms debounce, or while the answer is on its way, navigated with the old
     word. Each keystroke now writes the box's word into them straight away; the
     answer, when it comes, writes the same word again. The request itself, its
     `hx-sync` ordering and the history entries are untouched. A tab's count
     still describes the last answer until the next one replaces it. */
  function carryRegisterWord(box) {
    var word = box.value;
    document.querySelectorAll("#teemad-olekud a[href]").forEach(function (link) {
      var href = link.getAttribute("href") || "";
      var at = href.indexOf("?");
      var params = new URLSearchParams(at >= 0 ? href.slice(at + 1) : "");
      if (word) {
        params.set("q", word);
      } else {
        params.delete("q");
      }
      params.delete("leht");
      link.setAttribute("href", (at >= 0 ? href.slice(0, at) : "") + "?" + params.toString());
    });
    var hidden = document.getElementById("teemad-filtri-q");
    if (hidden) {
      hidden.value = word;
    }
  }

  document.addEventListener("input", function (event) {
    if (event.target && event.target.id === "teemad-otsing") {
      carryRegisterWord(event.target);
    }
  });

  /* What is under the pointer stays under the pointer (QA-03 / F-10).

     A block that fills in by itself a moment after somebody typed — `Sarnased
     teemad`'s cards (~600 px of them), a date's weekend sentence — pushed
     everything below it down, and the click already on its way to a field
     further down landed on whatever had moved there: a stage chip, «Seo
     olemasoleva teemaga», «Testandmed». The block keeps its place in the form
     and nothing is hidden or collapsed; when it grows or shrinks while the
     pointer (or, without a pointer, the focused field) is below it, the page
     scrolls by the same amount in the same frame, so the content below stays
     where it was on the screen and the block opens upward, above the reader's
     attention. A pointer above the block — still in the title — needs nothing:
     what moves is not under it. The browser's own scroll anchoring does this
     only for a change entirely above the viewport.

     **The pointer decides only when it moved after the last keystroke.**
     Somebody still typing the title with the mouse resting lower down is
     working in the title: scrolling the page then carried the field being
     typed into off the screen, and the next keystroke made the browser jump
     back to it. While typing continues the focused field is what stays still. */
  var lastPointerY = null;
  var lastPointerAt = 0;
  var lastKeyAt = 0;
  function notePointer(event) {
    lastPointerY = event.clientY;
    lastPointerAt = Date.now();
  }
  document.addEventListener("pointermove", notePointer, { passive: true });
  document.addEventListener("pointerdown", notePointer, { passive: true });
  document.addEventListener(
    "keydown",
    function () {
      lastKeyAt = Date.now();
    },
    { passive: true, capture: true },
  );
  /* On a tall screen a short page cannot scroll by as much as the block grew
     (QA-04 closeout, D2: at 1300 px the control still moved 146 of 388 px), so
     the page first gets that much empty room after its last element. The room
     is only ever added, never content: the action bar stays last. */
  var stillRoom = null;
  function giveScrollRoom(px) {
    if (!stillRoom) {
      stillRoom = document.createElement("div");
      stillRoom.setAttribute("aria-hidden", "true");
      stillRoom.setAttribute("data-scroll-room", "");
      stillRoom.style.height = "0px";
      document.body.appendChild(stillRoom);
    }
    stillRoom.style.height = parseFloat(stillRoom.style.height) + Math.ceil(px) + "px";
  }
  var stillHeights = new WeakMap();
  var stillObserver =
    typeof window.ResizeObserver === "function"
      ? new window.ResizeObserver(function (entries) {
          entries.forEach(function (entry) {
            var element = entry.target;
            var before = stillHeights.get(element);
            var now = element.getBoundingClientRect();
            stillHeights.set(element, now.height);
            if (before === undefined || before === now.height || !element.isConnected) {
              return;
            }
            var below = false;
            if (lastPointerY !== null && lastPointerAt >= lastKeyAt) {
              below = lastPointerY > now.top;
            } else if (document.activeElement && document.activeElement !== document.body) {
              below = !!(
                element.compareDocumentPosition(document.activeElement) &
                Node.DOCUMENT_POSITION_FOLLOWING
              ) && !element.contains(document.activeElement);
            }
            if (below) {
              var grow = now.height - before;
              var room =
                document.documentElement.scrollHeight - window.innerHeight - window.scrollY;
              if (grow > room) {
                giveScrollRoom(grow - room);
              }
              window.scrollBy(0, grow);
            }
          });
        })
      : null;

  function keepStillBelow(element, initialHeight) {
    if (!stillObserver || !element || stillHeights.has(element)) {
      return;
    }
    stillHeights.set(
      element,
      initialHeight === undefined ? element.getBoundingClientRect().height : initialHeight,
    );
    stillObserver.observe(element);
  }

  var similar = document.getElementById("sarnased-teemad");
  if (similar) {
    keepStillBelow(similar);
  }

  /* A button that starts a long request says so while it runs and cannot be
     pressed twice: «Käivita kohe» of «Varasemad seisukohad» becomes «Otsin…»
     (owner, 20.12.2026). The form carries what the button would have posted in
     a hidden field, so disabling the button sends the same request. */
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.querySelector) {
      return;
    }
    var button = form.querySelector("button[data-busy-label]");
    if (!button || button.disabled) {
      return;
    }
    button.textContent = button.getAttribute("data-busy-label");
    button.setAttribute("aria-busy", "true");
    button.disabled = true;
  });

  restoreDraftText();
})();
