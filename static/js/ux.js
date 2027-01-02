/*
 * Koda Õigusloome — behaviour added by the 2026-08-27 UX pass.
 *
 * The same rule app.js follows: nothing here is the only way to do anything.
 * Every keyboard move has a visible control that does the same thing, every
 * disclosure is a real <details>, and every date a chip fills in was computed
 * by the server in Europe/Tallinn and delivered on the element — this file
 * never works out what "next week" means.
 *
 * Its own file rather than more of app.js, for the reason ux.css is its own
 * file: the pass is additive and stays separable.
 */
(function () {
  "use strict";

  /* Bound once per element, so a re-bind after an HTMX swap costs nothing and
     duplicates no listener. Same idiom as app.js. */
  function once(element, name) {
    var key = "uxbound" + name;
    if (element.dataset[key]) {
      return false;
    }
    element.dataset[key] = "1";
    return true;
  }

  /* Whether a keystroke belongs to whatever the person is editing. A shortcut
     that fires inside a text box is a shortcut that eats text. */
  function isEditing(target) {
    if (!target || !target.closest) {
      return false;
    }
    if (target.isContentEditable) {
      return true;
    }
    var name = (target.tagName || "").toLowerCase();
    if (name === "input" || name === "textarea" || name === "select") {
      return true;
    }
    /* Inside an open popover or dialog the keys belong to it. */
    return Boolean(target.closest("dialog, [role=dialog], details[open] form"));
  }

  /* ---- Arriving at the next step from another page ----------------------
   * `Määra` on Minu asjad, and `Muuda` / `Märgi tehtuks` / `Vaatasin üle…` in a
   * work row's menu, are the product's most repeated request — and all four are
   * links to *another* page, so nothing bound on this page runs for them. They
   * used to name `#jargmiseks`, which is not an id anything renders; the
   * browser found nothing, and arrival left the reader at the top of the
   * document with the composer shut (UX-003).
   *
   * They now name the two elements that actually exist, and this opens the
   * destination, scrolls it into view and puts the cursor in it on arrival.
   *
   * The two destinations are not interchangeable, because the control each link
   * promises lives in a different place: recording that a task is done is
   * `PRAEGUNE TEGEVUS`, and *changing what the task is* is the `Muuda` /
   * `+ Järgmine tegevus` disclosure (docs/adr/0075 §3, §9).
   *
   * Those write surfaces render only for a writer on an open Matter
   * (matters/partials/overview.html), so `#lisa-jargmine` can legitimately be
   * absent. Falling back to `#praegune-tegevus` — which every open Matter has; a
   * closed one has neither, and the page then stays at its top, at the banner —
   * is what stops a link from stranding the browser at `scrollY = 0` the way the
   * broken fragment did. This never opens a panel on an ordinary page load: it
   * runs once, on a hash somebody followed deliberately.
   *
   * **On `load`, not on `DOMContentLoaded`, and that is not a detail.**
   * Navigating to a fragment makes the browser run its own focusing steps on
   * the indicated element, and a `<details>` is not focusable — so the browser
   * puts focus back on `<body>`. It does that *after* `DOMContentLoaded`, which
   * silently undid the focus this sets: measured in Chromium, the composer
   * opened correctly and the caret was on the body. Running last is the only
   * order in which the focus survives. */
  /* The ids a link from another page may name, and every one of them is an
     element some render of the Teema page really has.

     `lisa-jargmine` is `Muuda` beside a task and `+ Lisa tegevus` on a Matter
     with none (docs/adr/0126 §1) — Minu asjad's `Määra` lands there. It
     landed on `lisa-marge` (`+ Märge · Tavaline`) until that left `+ Lisa`
     on 2026-10-07; an old link naming it now does nothing rather than open a
     deadline form.

     `vaatasin-ule` is Minu asjad's `Vaatasin üle…`: the review disclosure
     beside a step that waits, opened with the caret in its date box. Where the
     step has since become a plan the panel is not drawn, and arrival falls back
     to `PRAEGUNE TEGEVUS` like the others (ENG-021). */
  var NEXT_STEP_TARGETS = ["praegune-tegevus", "lisa-jargmine", "vaatasin-ule"];

  /* A planned action's own `✓ Tehtud` (`planeeritud-tehtud-<pk>`) and `Muuda`
     (`planeeritud-<pk>`) in `PRAEGUNE TEGEVUS` — Minu asjad's `Lisa tulemus…`
     and `Muuda` on a planned row (docs/adr/0143, 0144 §1). Opened and focused
     like the others; where the panel is not drawn (the action has since been
     finished, or the reader may not write) arrival lands on the zone and opens
     nothing, because the current step's `✓ Tehtud` would finish a different
     step. */
  var PLANNED_TARGET = /^planeeritud-(?:tehtud-)?[0-9a-f-]{36}$/;

  /* Open whatever kind of disclosure this destination is, and say whether it
   * was one.
   *
   * Two shapes, because the destinations are two kinds of control:
   * `#lisa-jargmine` is `Muuda` in PRAEGUNE TEGEVUS, a lone `<details>`;
   * `#lisa-marge` is a `LISA TEEMALE` panel, which since 2026-09-14 is a plain
   * element revealed by its own radio. Both have to be opened before the
   * scroll, or the browser centres a box of the wrong height and the field
   * inside it is not focusable at all. */
  function revealDisclosure(target) {
    if (!target) {
      return false;
    }
    /* A panel of the current step's toolbar (`✓ Tehtud | Vaatasin üle |
       Muuda`, UI-10) is opened by its own button, so the button says so too
       (static/js/matter-actions.js). */
    var toolbar = window.JuristidMatterActions;
    if (toolbar && target.id && toolbar.open(target.id)) {
      return true;
    }
    if (target.tagName === "DETAILS") {
      target.open = true;
      return true;
    }
    var pick = target.id ? document.getElementById(target.id + "-valik") : null;
    if (!pick) {
      return false;
    }
    pick.checked = true;
    return true;
  }

  /* `✓ Tehtud`, opened, and the `Mida tegid?` box inside it — or `null` on a
     Matter with no open step or for a reader who may not write. By id: the
     current step's own typed form, drawn before it, has a textarea too
     (docs/adr/0133 §4, §6). The panel opens off its checkbox, as a
     `LISA TEEMALE` panel opens off its radio (docs/adr/0140 §1). */
  function openDoneForm() {
    /* The panel opens off its button in the step's toolbar since UI-10
       (static/js/matter-actions.js). */
    var toolbar = window.JuristidMatterActions;
    var box = document.getElementById("id_praegune_body");
    if (!toolbar || !box || !toolbar.open("tehtud")) {
      return null;
    }
    return box;
  }

  function focusQuietly(element) {
    /* The scroll is ours, just above; focusing again would fight it. */
    try {
      element.focus({ preventScroll: true });
    } catch (error) {
      element.focus();
    }
  }

  function arriveAtNextStep() {
    var wanted = (window.location.hash || "").slice(1);
    var planned = PLANNED_TARGET.test(wanted);
    if (!planned && NEXT_STEP_TARGETS.indexOf(wanted) === -1) {
      return;
    }
    var target = document.getElementById(wanted) || document.getElementById("praegune-tegevus");
    if (!target) {
      return;
    }
    if (planned && target.id !== wanted) {
      target.scrollIntoView({ block: "center", behavior: "auto" });
      focusQuietly(target);
      return;
    }
    if (revealDisclosure(target)) {
      /* Opened before scrolling, so the box is its real height when it is
         centred, and so the field inside it is focusable at all. */
      target.scrollIntoView({ block: "center", behavior: "auto" });
      /* `[data-composer-focus]` first, then the first visible control. Not
         `input` in general: every form here opens with a hidden CSRF token.

         The attribute names the box the person is meant to type in where
         the first control is something else — a date box that arrives
         already filled, say. */
      var box =
        target.querySelector("[data-composer-focus]") ||
        target.querySelector("textarea, select, input:not([type=hidden])");
      if (box) {
        box.focus();
      }
      return;
    }
    /* `PRAEGUNE TEGEVUS`. The control this link promised is the box that
       records what was done, so that is what takes the cursor — behind
       `✓ Tehtud` since docs/adr/0133, which is opened first; a Matter with no
       open task, or a reader who may not write, renders no box and the zone
       itself is focused through its `tabindex="-1"`. */
    var done = openDoneForm();
    target.scrollIntoView({ block: "center", behavior: "auto" });
    focusQuietly(done || target);
  }

  document.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || isEditing(event.target)) {
      return;
    }
    if (event.key !== "l" && event.key !== "L") {
      return;
    }
    /* `L` for «lisa»: the box where ordinary work gets written down. On a
       Matter with a current task that is `✓ Tehtud`'s `Mida tegid?`; on one
       without, it is `+ Lisa tegevus` in `PRAEGUNE TEGEVUS` — the one
       ordinary way to add work since `+ Lisa · Tavaline` left (2026-10-07).
       Never a `+ Lisa` sub-choice: `Arvamuse tähtaeg` is first there, and a
       shortcut for work is not a shortcut for a deadline. */
    var box = openDoneForm();
    if (box) {
      event.preventDefault();
      box.focus();
      return;
    }
    /* `+ Lisa tegevus` is the action row's first choice since UI-09, opened
       off its radio like every other choice there. */
    var addWork = document.getElementById("lisa-jargmine");
    if (!addWork || !revealDisclosure(addWork)) {
      return;
    }
    event.preventDefault();
    addWork.scrollIntoView({ block: "center", behavior: "auto" });
    var first = addWork.querySelector("[data-composer-focus]") ||
      addWork.querySelector("textarea, input:not([type=hidden]), select");
    if (first) {
      focusQuietly(first);
    }
  });

  /* `+ Lisa → Arvamuse tähtaeg` beside a request that is still current: the
     link opens the header's own `Arvamuse tähtaeg` editor, where moving or
     replacing it is asked. Without scripting it is a link to the header. */
  document.addEventListener("click", function (event) {
    var link = event.target.closest ? event.target.closest("[data-open-deadline-editor]") : null;
    if (!link) {
      return;
    }
    var editor = document.querySelector("[data-deadline-editor]");
    if (!editor) {
      return;
    }
    event.preventDefault();
    editor.open = true;
    editor.scrollIntoView({ block: "center", behavior: "auto" });
    var field = editor.querySelector("input:not([type=hidden])");
    if (field) {
      focusQuietly(field);
    }
  });

  /* ---- Quick dates in the composer --------------------------------------
   * Each chip carries the date the server resolved for it, written the way the
   * Estonian date control reads it, plus the label to show once it is chosen
   * ("+1 nädal → N 03.09"). Clicking one fills the exact-date field, which is
   * the field that is actually submitted and validated — the chip is a faster
   * way to type into it and nothing more.
   */
  function bindQuickDates(scope) {
    scope.querySelectorAll("[data-quickdate-group]").forEach(function (group) {
      if (!once(group, "QuickDate")) {
        return;
      }
      var field = document.getElementById(group.getAttribute("data-quickdate-group"));
      if (!field) {
        return;
      }
      var chips = group.querySelectorAll("[data-quickdate]");
      var sync = function () {
        chips.forEach(function (chip) {
          var chosen = chip.getAttribute("data-quickdate") === field.value;
          chip.classList.toggle("is-selected", chosen);
          chip.setAttribute("aria-pressed", chosen ? "true" : "false");
          var label = chip.getAttribute(chosen ? "data-label-chosen" : "data-label-default");
          if (label) {
            chip.textContent = label;
          }
        });
      };
      chips.forEach(function (chip) {
        chip.addEventListener("click", function () {
          field.value = chip.getAttribute("data-quickdate");
          field.dispatchEvent(new Event("change", { bubbles: true }));
          sync();
        });
      });
      field.addEventListener("change", sync);
      field.addEventListener("input", sync);
      /* A box drawn on today (`data-today-default`) is renewed by app.js when
         its form is entered after midnight, without an event of its own; the
         pressed chip is re-read after that, so «Täna» is never lit beside a
         day it no longer names. */
      if (field.hasAttribute("data-today-default") && field.form) {
        field.form.addEventListener("focusin", function () {
          window.setTimeout(sync, 0);
        });
      }
      sync();
    });
  }

  /* ---- Where the publication-date default used to live -------------------
   * `bindPublicationDate` filled the `+ Ülevaade / uudis` date box with today
   * the moment somebody started typing an address, on the reasoning that
   * pasting a link *is* choosing the published path and retyping today's date
   * after that is pure friction (ADR 0085 §3).
   *
   * Lawyer testing measured the other half of that trade. The date appeared
   * before anybody had thought about it, it looked correct, and it was
   * accepted — so the file filled up with publication dates the application had
   * proposed and nobody had checked, indistinguishable afterwards from dates
   * somebody knew. The commonest real save turned out to be an address out of a
   * search result whose publication day is genuinely unknown.
   *
   * So the island is withdrawn, along with the server-side `initial` on the
   * publish form's own date box, and an empty date box now means *unknown* —
   * which is a thing the record may hold since ADR 0089 §8. There is no
   * replacement behaviour here on purpose: the honest default for a fact nobody
   * knows is nothing at all.
   */

  /* ---- A refused save takes the person to the thing that needs fixing ----
   * A save can be refused correctly and still leave nobody any the wiser. Two
   * ways it happened:
   *
   *   * On the Teema page every save swaps `#teema-vaade`, and a swap leaves
   *     focus on `<body>` — so somebody who pressed `Salvesta` landed at the
   *     top of the document with the explanation somewhere below them.
   *   * On `Uus teema` the refusal is a full-page render, and the first
   *     genuinely invalid field is often `Järgmiseks`, eleven blocks down. The
   *     page came back looking unchanged, with the reason off-screen.
   *
   * The message is announced by its `role="alert"`; this is the other half, and
   * it is what «errors move focus appropriately» means (§33).
   *
   * **The control that is wrong, not the first control on the form.** This used
   * to focus whatever the form's first field happened to be, which on a long
   * form is a different field from the one that was refused — so it scrolled
   * somebody to the top of a form to look at a box that was perfectly fine.
   */
  var FOCUSABLE = "textarea:not([hidden]), select:not([hidden]), " +
    "input:not([type=hidden]):not([hidden])";

  /* The container conventions this application renders an error inside. The
     error is written *after* the control it belongs to everywhere, so the
     container is the reliable way back to it — once the id relation below has
     had its say. */
  var FIELD_CONTAINERS = "label, .field, fieldset, .cx-f, .createform__row, .addform";

  function focusableIn(node) {
    if (!node || !node.matches) {
      return null;
    }
    if (node.matches(FOCUSABLE)) {
      return node.disabled ? null : node;
    }
    /* A fieldset (or any group) named by the message: its first control that
       can take the cursor — for the provenance radios, the first radio. */
    return node.querySelector(
      "input:not([type=hidden]):not([hidden]):not([disabled]), " +
      "textarea:not([hidden]):not([disabled]), select:not([hidden]):not([disabled])"
    );
  }

  /* The control the message is *about*, by the relation the markup already
     states (2026-10-17 audit, JUX-003). The Teema page's forms print their
     refusals as direct children of `form.addform`, so the container lookup
     climbed to the form and returned its first control — the organisation
     search for an empty Lisa tagasiside, a perfectly good `Kirjeldus` for a Muu
     with no day. The id relation is exact: Django points a refused widget's
     `aria-describedby` at `<id>_error`, the provenance fieldset and the
     organisation search name their messages the same way, and failing that the
     message's own id spells the control's. */
  function controlByRelation(problem, form) {
    var id = problem.id;
    if (!id) {
      return null;
    }
    var found = null;
    Array.prototype.some.call(form.querySelectorAll("[aria-describedby]"), function (node) {
      var ids = (node.getAttribute("aria-describedby") || "").split(/\s+/);
      if (ids.indexOf(id) === -1) {
        return false;
      }
      found = focusableIn(node);
      return Boolean(found);
    });
    if (found) {
      return found;
    }
    var suffix = "_error";
    if (id.slice(-suffix.length) === suffix) {
      var named = document.getElementById(id.slice(0, -suffix.length));
      if (named && form.contains(named)) {
        return focusableIn(named);
      }
    }
    return null;
  }

  function controlForError(problem, form) {
    var related = controlByRelation(problem, form);
    if (related) {
      return related;
    }
    /* Inside the same field wrapper, which is the common case and the exact
       answer: one label, one control, one message under it. The form itself
       is not a field wrapper: "its first control" is the wrong answer this
       lookup exists to avoid. */
    var container = problem.closest(FIELD_CONTAINERS);
    if (container && container !== form) {
      var owned = container.querySelector(FOCUSABLE);
      if (owned) {
        return owned;
      }
    }
    /* Otherwise the nearest control *above* the message. `Millal?` puts its
       refusal on the row rather than inside the «Kuupäev…» disclosure, so the
       message and the box are siblings rather than parent and child. */
    var previous = null;
    Array.prototype.some.call(form.querySelectorAll(FOCUSABLE), function (control) {
      if (problem.compareDocumentPosition(control) & Node.DOCUMENT_POSITION_PRECEDING) {
        previous = control;
        return false;
      }
      return true;
    });
    return previous;
  }

  function revealAndFocus(target, anchor) {
    /* Every closed disclosure between here and the surface, opened outermost
       first: a field inside a closed `<details>` has no box to scroll to and
       cannot take focus at all. */
    var node = target;
    var closed = [];
    while (node) {
      var details = node.closest ? node.closest("details:not([open])") : null;
      if (!details) {
        break;
      }
      closed.unshift(details);
      node = details.parentElement;
    }
    closed.forEach(function (details) {
      details.open = true;
    });

    /* Immediate, not smooth: this is a correction, not a tour. The clearance
       under the sticky bar is `scroll-margin-top` in the stylesheet rather than
       an offset computed here, so the bar's height lives in one place. */
    (anchor || target).scrollIntoView({ block: "start", behavior: "auto" });
    if (target && target.focus) {
      focusQuietly(target);
    }
  }

  /* ---- …and says so out loud --------------------------------------------
   * Focus alone is not an announcement: a field message has no live role, and
   * the cursor landing on a radio reads the radio (2026-10-17 audit, JUX-003;
   * WCAG 4.1.3).
   *
   * Each message of the refused form is put back into the page as an alert:
   * the same element, cloned with `role="alert"` and swapped in for itself. An
   * alert is announced when it is *inserted*; setting the role on a message the
   * swap has already inserted would say nothing, and a separate region holding a
   * copy of the sentence would put every refusal on the page twice. The id is
   * the clone's too, so every `aria-describedby` still names it. */
  function announceAsAlert(message) {
    if (!message || message.getAttribute("role") === "alert" || !message.parentNode) {
      return message;
    }
    var alert = message.cloneNode(true);
    alert.setAttribute("role", "alert");
    message.parentNode.replaceChild(alert, message);
    return alert;
  }

  function focusFirstRefusal(scope) {
    var root = scope && scope.querySelector ? scope : document;
    /* Nothing at all when the save succeeded — this must never take the cursor
       off an ordinary page load. */
    var problem = root.querySelector(".field__error");
    if (problem) {
      var refusedForm = problem.closest("form") || root;
      Array.prototype.forEach.call(
        refusedForm.querySelectorAll(".field__error"),
        announceAsAlert
      );
      problem = root.querySelector(".field__error");
    }
    if (!problem) {
      /* A form-level refusal with no field of its own: «Kirjelda tegevust või
         vali, mida veel salvestada» names no box, so guessing one would put the
         cursor somewhere the message is not about. The summary itself takes it.

         `tabindex` is set here rather than written into twenty-one templates.
         A paragraph is not focusable, and `-1` makes it focusable to script
         without putting it in the tab order — so the announcement is reachable
         and nothing new appears between two fields for a keyboard user. Set at
         the moment of use, so the attribute only ever exists on a message that
         is actually on the page. */
      var summary = root.querySelector(".formerror");
      if (summary) {
        summary = announceAsAlert(summary);
        summary.setAttribute("tabindex", "-1");
        revealAndFocus(summary, summary);
      }
      return;
    }
    var form = problem.closest("form");
    if (!form) {
      return;
    }
    var field = controlForError(problem, form);
    if (field) {
      revealAndFocus(field, field.closest(FIELD_CONTAINERS) || field);
    } else {
      problem.setAttribute("tabindex", "-1");
      revealAndFocus(problem, problem);
    }
  }

  /* ---- LISA TEEMALE: the chip you already chose closes the form ---------
   * The zone is a *choice* of seven operations, and the browser now keeps that
   * on its own: one radio `name` means choosing a second operation unchecks the
   * first, `:checked` reveals its form and paints its chip, and a refusal that
   * comes back with the radio checked server-side reopens the panel it came
   * from. None of that needs a script, which is why none of it is here
   * (templates/matters/partials/add_to_matter.html).
   *
   * What a radio group cannot do is go back to nothing chosen. This adds that
   * one behaviour: clicking the chip that is already active puts the bar back
   * to seven closed choices. With scripting off the bar still opens every form
   * and switches between them — what is lost is the click-to-close, not the
   * capability.
   *
   * Deliberately **not** `data-uxpopover`. That contract also closes on any
   * click outside the disclosure, which is right for a menu and wrong for a
   * form somebody is typing into: the browser lane caught it shutting under the
   * cursor mid-entry and taking the field with it (docs/adr/0074 §20).
   *
   * `Muuda` in PRAEGUNE TEGEVUS is still a lone `<details>` and needs nothing
   * here: it has no siblings to close and nothing to un-choose.
   */
  function bindAddPanels(scope) {
    scope.querySelectorAll("[data-addpick]").forEach(function (pick) {
      if (!once(pick, "AddPick")) {
        return;
      }
      /* The label is the visible control, so the click arrives there and is
         forwarded to the radio by the browser. Intercepting it on the label —
         before the forwarding — is what makes "already chosen" observable at
         all: by the time a `click` reaches the input it is checked either way. */
      var chip = pick.parentNode
        ? pick.parentNode.querySelector('label[for="' + pick.id + '"]')
        : null;
      /* A kind inside an open panel (`Lisa liik`) is not un-chosen by clicking
         it: one kind arrives chosen with its form open, and pressing its chip
         to fill it in used to shut the form instead (UI test 22.12.2026,
         P4-015). The panel's own chip closes the lot. */
      if (!chip || pick.closest(".cx-panels--sub")) {
        return;
      }
      chip.addEventListener("click", function (event) {
        if (!pick.checked) {
          return;
        }
        event.preventDefault();
        pick.checked = false;
      });
    });
  }

  /* ---- The file affordance -----------------------------------------------
   * The dashed box is a `<label>` over a hidden file input, so choosing a file
   * works with no script at all. This adds the two things a script can add:
   * dragging a file onto it, and saying which file was chosen.
   *
   * The prompt is restored on an empty selection, so clearing the picker does
   * not leave the box claiming a file that is no longer attached.
   */
  function bindFileDrop(scope) {
    scope.querySelectorAll("[data-filedrop]").forEach(function (drop) {
      if (!once(drop, "FileDrop")) {
        return;
      }
      var field = drop.querySelector("input[type=file]");
      var text = drop.querySelector("[data-filedrop-text]");
      if (!field || !text) {
        return;
      }
      var prompt = text.innerHTML;
      /* One name, or how many. Every workspace control now takes several files,
         and listing eight filenames inside a dashed box is a box nobody can
         read — the count is what somebody checks before pressing Salvesta
         (brief §21). */
      var show = function () {
        var files = field.files;
        var count = files ? files.length : 0;
        drop.classList.toggle("is-chosen", count > 0);
        if (count === 1) {
          text.textContent = files[0].name;
        } else if (count > 1) {
          text.textContent = count + " faili";
        } else {
          text.innerHTML = prompt;
        }
      };
      field.addEventListener("change", show);
      show();
    });
  }

  /* ---- A display title, edited only when asked --------------------------
   * A queued file reads as one line — its title, a ✎, its size, a × — and the
   * title is the filename until somebody changes it. Only the ✎ turns it into
   * a box, and only for that file: a queue of eight files is eight lines to
   * read, not eight boxes to tab through (owner's round, 2026-10-08).
   *
   * One behaviour, delegated on the document, for every row that carries this
   * markup — the queue rows built below and Uus teema's staged rows, which the
   * server renders (templates/matters/partials/intake_files.html):
   *
   *   <span class="titleedit" data-title-edit data-title-original="a.pdf">
   *     <span class="titleedit__text" data-title-edit-text>a.pdf</span>
   *     <button type="button" class="titleedit__open" data-title-edit-open
   *             aria-label="Muuda pealkirja: a.pdf" title="Muuda pealkirja">✎</button>
   *     <span class="titleedit__original" data-title-edit-original hidden>a.pdf</span>
   *     <input type="hidden" name="…" value="a.pdf" data-title-edit-value>
   *   </span>
   *
   * The hidden input is what the form posts, and it changes only on a
   * confirm — Enter, or leaving the box. Escape puts the previous title back,
   * and so does confirming an empty box: a file always has a title. The box
   * itself is unnamed, so an edit still open never posts a value beside the
   * hidden one (`UploadTitlesMiddleware` pairs titles and files by count).
   * Once the title differs from the filename, the filename stays on the row,
   * muted, because it is what the stored version keeps.
   */
  var TITLE_MAX_LENGTH = 400;

  /* Whether a pointer is pressed right now. Leaving the box by pressing a
     button — `Salvesta`, another file's `×` — blurs it on the press; closing
     it then reshapes the row under the pointer before the release, and the
     click can land beside what it was aimed at. So the value is kept at once
     and the box closes after the release. */
  var pointerHeld = false;
  document.addEventListener(
    "pointerdown",
    function () {
      pointerHeld = true;
    },
    true
  );
  ["pointerup", "pointercancel"].forEach(function (name) {
    document.addEventListener(
      name,
      function () {
        pointerHeld = false;
      },
      true
    );
  });

  function afterRelease(callback) {
    var done = false;
    var run = function () {
      if (done) {
        return;
      }
      done = true;
      document.removeEventListener("pointerup", run, true);
      document.removeEventListener("pointercancel", run, true);
      /* After the click the release produces, which is dispatched in the
         same task. */
      window.setTimeout(callback, 0);
    };
    document.addEventListener("pointerup", run, true);
    document.addEventListener("pointercancel", run, true);
  }

  function titleParts(box) {
    return {
      text: box.querySelector("[data-title-edit-text]"),
      open: box.querySelector("[data-title-edit-open]"),
      original: box.querySelector("[data-title-edit-original]"),
      value: box.querySelector("[data-title-edit-value]"),
      editor: box.querySelector("[data-title-edit-input]"),
    };
  }

  /* Paints the confirmed title, and the filename beside it once they differ. */
  function showTitle(box) {
    var parts = titleParts(box);
    if (!parts.value) {
      return;
    }
    var title = parts.value.value;
    var original = box.getAttribute("data-title-original") || "";
    if (parts.text) {
      parts.text.textContent = title;
    }
    if (parts.original) {
      parts.original.hidden = !original || title === original;
    }
  }

  /* The title a redraw should keep: what is confirmed, or what is being
     typed if the box is still open — a second drop while somebody is
     mid-word is not a reason to lose the word. */
  function currentTitle(box) {
    var parts = titleParts(box);
    var typed = parts.editor ? parts.editor.value.trim() : "";
    return typed || (parts.value ? parts.value.value : "");
  }

  function openTitleEdit(box) {
    var parts = titleParts(box);
    if (!parts.value) {
      return null;
    }
    if (parts.editor) {
      parts.editor.focus();
      return parts.editor;
    }
    var previous = parts.value.value;
    var original = box.getAttribute("data-title-original") || previous;
    var editor = document.createElement("input");
    editor.type = "text";
    editor.className = "field__input field__input--compact titleedit__input";
    editor.maxLength = TITLE_MAX_LENGTH;
    editor.autocomplete = "off";
    editor.value = previous;
    editor.setAttribute("aria-label", "Pealkiri: " + original);
    editor.setAttribute("data-title-edit-input", "");

    var closed = false;
    var keep = function () {
      parts.value.value = editor.value.trim() || previous;
    };
    var close = function (refocus) {
      if (closed) {
        return;
      }
      closed = true;
      editor.remove();
      [parts.text, parts.open].forEach(function (part) {
        if (part) {
          part.hidden = false;
        }
      });
      showTitle(box);
      if (refocus && parts.open) {
        parts.open.focus();
      }
    };

    editor.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        keep();
        if (event.ctrlKey || event.metaKey) {
          /* The surrounding form's own save shortcut (static/js/app.js): it
             goes on, and posts the title just typed. */
          return;
        }
        /* Never the form's implicit submission. */
        event.preventDefault();
        event.stopPropagation();
        close(true);
      } else if (event.key === "Escape") {
        /* Stopped here, so the panel around it stays open. */
        event.preventDefault();
        event.stopPropagation();
        close(true);
      }
    });
    editor.addEventListener("blur", function () {
      if (closed || !editor.isConnected) {
        return;
      }
      keep();
      if (pointerHeld) {
        afterRelease(function () {
          close(false);
        });
      } else {
        close(false);
      }
    });

    [parts.text, parts.open, parts.original].forEach(function (part) {
      if (part) {
        part.hidden = true;
      }
    });
    box.insertBefore(editor, box.firstChild);
    editor.focus();
    editor.select();
    return editor;
  }

  document.addEventListener("click", function (event) {
    var opener = event.target.closest ? event.target.closest("[data-title-edit-open]") : null;
    var box = opener && opener.closest("[data-title-edit]");
    if (!box) {
      return;
    }
    event.preventDefault();
    openTitleEdit(box);
  });

  /* A title put back from outside — a poll re-rendering Uus teema's staged
     rows restores what was confirmed (static/js/app.js `applyFragment`) — is
     announced with a `change` on the hidden input, and the text follows. */
  document.addEventListener("change", function (event) {
    var value = event.target;
    var box =
      value && value.matches && value.matches("[data-title-edit-value]")
        ? value.closest("[data-title-edit]")
        : null;
    if (box) {
      showTitle(box);
    }
  });

  /* `+ Kaasamine · Lisa tagasiside` (owner's UX round, stage 3). A linked
     round fixes the provenance at «Saadeti Kojale»: choosing one checks it and
     disables «Avaldatud mujal», clearing the round gives the choice back — and
     nothing is chosen for a form with no round (docs/adr/0091 §3.2). Leaving
     «Saadeti Kojale» clears `Liige`, which the stylesheet then hides, so a
     hidden box never posts a refused answer. The form refuses both on the
     server whatever this does (docs/adr/0095 §4).

     Whether «Saadeti Kojale» is the round's answer or the person's goes with
     the post (`provenance_implied`), so a refused form is redrawn knowing it
     and clearing the round there still keeps an answer the person chose, and
     their `Liige` with it (docs/adr/0170 §3; 2026-10-17 audit, JQA-004). */
  function markImplied(form, radio, implied) {
    if (implied) {
      radio.setAttribute("data-feedback-implied", "");
    } else {
      radio.removeAttribute("data-feedback-implied");
    }
    var flag = form.querySelector("[data-feedback-implied-flag]");
    if (flag) {
      flag.value = implied ? "1" : "";
    }
  }

  document.addEventListener("change", function (event) {
    var control = event.target;
    var form = control && control.closest ? control.closest("[data-feedback-form]") : null;
    if (!form) {
      return;
    }
    var radios = form.querySelectorAll('input[name="provenance"]');
    if (control.name === "provenance") {
      /* The person stated it: no longer an answer implied by a round. */
      Array.prototype.forEach.call(radios, function (radio) {
        markImplied(form, radio, false);
      });
    }
    if (control.name === "engagement") {
      var linked = Boolean(control.value);
      Array.prototype.forEach.call(radios, function (radio) {
        if (radio.value === "RECEIVED") {
          if (linked && !radio.checked) {
            radio.checked = true;
            markImplied(form, radio, true);
          } else if (!linked && radio.hasAttribute("data-feedback-implied")) {
            /* Implied by the round (or by `Tehtud`), never stated: clearing
               the round leaves the question unanswered again. */
            radio.checked = false;
            markImplied(form, radio, false);
          }
        } else {
          radio.disabled = linked;
          if (linked) {
            radio.checked = false;
          }
          /* The reason, in words, for the choice that cannot be made
             (`[data-feedback-round-note]`, 2026-10-17 audit JUX-004). */
          var note = form.querySelector("[data-feedback-round-note]");
          if (note && note.id) {
            if (linked) {
              radio.setAttribute("aria-describedby", note.id);
            } else if (radio.getAttribute("aria-describedby") === note.id) {
              radio.removeAttribute("aria-describedby");
            }
          }
        }
      });
    }
    var received = form.querySelector('input[name="provenance"][value="RECEIVED"]');
    var member = form.querySelector('input[name="source_is_member"]');
    if (member && received && !received.checked) {
      member.checked = false;
    }
  });

  /* The same markup as the server renders, for a row built here. */
  function titleEditFor(name, title, original) {
    var box = document.createElement("span");
    box.className = "titleedit";
    box.setAttribute("data-title-edit", "");
    box.setAttribute("data-title-original", original);

    var text = document.createElement("span");
    text.className = "titleedit__text";
    text.setAttribute("data-title-edit-text", "");
    box.appendChild(text);

    var open = document.createElement("button");
    open.type = "button";
    open.className = "titleedit__open";
    open.textContent = "✎";
    open.title = "Muuda pealkirja";
    open.setAttribute("aria-label", "Muuda pealkirja: " + original);
    open.setAttribute("data-title-edit-open", "");
    box.appendChild(open);

    var shown = document.createElement("span");
    shown.className = "titleedit__original";
    shown.textContent = original;
    shown.setAttribute("data-title-edit-original", "");
    box.appendChild(shown);

    var value = document.createElement("input");
    value.type = "hidden";
    value.name = name;
    value.value = title;
    value.setAttribute("data-title-edit-value", "");
    box.appendChild(value);

    showTitle(box);
    return box;
  }

  /* ---- The upload queue: one for every file control ---------------------
   * Every dropzone — the workspace panels' dashed box (`[data-filedrop]`) and
   * Uus teema's (`[data-upload-zone]`) — shares this, once, by delegation on
   * the document, so a panel swapped in by HTMX needs no binding of its own
   * (owner's round, 2026-10-07):
   *
   * - a dropped file joins the SAME queue as a picked one, added to what is
   *   already chosen rather than replacing it;
   * - each queued file is listed with its display title — the filename by
   *   default, changed with the ✎ beside it (above) — posted as
   *   `<field>__pealkiri` in the files' own order (app/core/middleware.py
   *   `UploadTitlesMiddleware`), its size and a `×`;
   * - a file dragged anywhere else on the page is refused rather than opened
   *   by the browser, so a near miss never navigates away from the form.
   */
  var canTransfer = (function () {
    try {
      return typeof DataTransfer === "function" && !!new DataTransfer().items;
    } catch (error) {
      return false;
    }
  })();

  function uploadSize(bytes) {
    if (bytes < 1024) {
      return bytes + " B";
    }
    if (bytes < 1024 * 1024) {
      return Math.round(bytes / 1024) + " KB";
    }
    return (bytes / (1024 * 1024)).toFixed(1).replace(".", ",") + " MB";
  }

  function uploadZoneOf(node) {
    return node && node.closest ? node.closest("[data-filedrop], [data-upload-zone]") : null;
  }

  function uploadQueueOf(field) {
    var zone = uploadZoneOf(field);
    if (!zone) {
      return null;
    }
    var inside = zone.querySelector("[data-upload-queue]");
    if (inside) {
      return inside;
    }
    var next = zone.nextElementSibling;
    if (next && next.hasAttribute("data-upload-queue")) {
      return next;
    }
    var list = document.createElement("ul");
    list.className = "uploadqueue";
    list.setAttribute("data-upload-queue", "");
    list.hidden = true;
    zone.parentNode.insertBefore(list, zone.nextSibling);
    return list;
  }

  /* The titles given so far, in the queue's order, so a redraw — a removal, a
     second drop — keeps what somebody wrote beside each file. */
  function typedUploadTitles(field) {
    var list = uploadQueueOf(field);
    return list
      ? Array.prototype.map.call(list.querySelectorAll("[data-title-edit]"), currentTitle)
      : [];
  }

  function setUploadFiles(field, files, titles) {
    var transfer = new DataTransfer();
    files.forEach(function (file) {
      transfer.items.add(file);
    });
    field.files = transfer.files;
    field.uploadQueueTitles = titles || null;
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function addUploadFiles(field, dropped) {
    var incoming = Array.prototype.slice.call(dropped || []);
    if (!incoming.length) {
      return;
    }
    if (!field.multiple) {
      incoming = incoming.slice(0, 1);
    }
    if (!canTransfer) {
      /* No DataTransfer to build with: the browser's own assignment is all
         there is, and a second drop replaces the first. */
      field.files = dropped;
      field.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    var current = field.multiple ? Array.prototype.slice.call(field.files || []) : [];
    var titles = field.multiple ? typedUploadTitles(field) : [];
    setUploadFiles(
      field,
      current.concat(incoming),
      titles.concat(
        incoming.map(function (file) {
          return file.name;
        })
      )
    );
  }

  /* ---- Upload limits, said before anything is sent ------------------------
   * The server's three ceilings (docs/adr/0182) — files per send, bytes per
   * file, bytes per send — are on `<body>` as `data-upload-max-*`, read from
   * settings (`evidence_uploads.upload_limit_attrs`), never written here.
   *
   * A selection past one of them used to be sent anyway: a whole-page 413 that
   * dropped everything typed (QA01-N2), or a refusal printed where nothing was
   * shown (QA01-N3). Now every file control is checked on each change:
   *
   * - a file over the per-file ceiling is named beside the control with its
   *   size and the limit, and can be removed there; it is never dropped from
   *   the input silently, so the save is held until it is removed or replaced;
   * - a selection over the count or the total says by how much, and the save
   *   is held — nothing is sent — while everything typed stays in the form;
   * - the server still refuses on its own (UploadLimitMiddleware): this only
   *   keeps a doomed request from being made.
   *
   * Uus teema's staging (static/js/app.js) asks `window.JuristidUploads`
   * which files may go, and hands it a staging 413's sentence.
   */
  /* A control may carry a lower count of its own (Uus teema and Saabunud:
     `data-upload-max-files`), and Uus teema says how many files the form
     already holds (`field.uploadAlready`, static/js/app.js): the cap is on the
     form's running total there, as the server counts it. */
  function uploadLimits(field) {
    var data = (document.body && document.body.dataset) || {};
    var read = function (value) {
      var number = parseInt(value, 10);
      return number > 0 ? number : 0;
    };
    var files = read(data.uploadMaxFiles);
    var own = field ? read(field.getAttribute("data-upload-max-files")) : 0;
    if (own && (!files || own < files)) {
      files = own;
    }
    return {
      files: files,
      already: field && typeof field.uploadAlready === "function" ? field.uploadAlready() : 0,
      fileBytes: read(data.uploadMaxFileBytes),
      totalBytes: read(data.uploadMaxTotalBytes),
    };
  }

  function limitSize(bytes) {
    var mib = 1024 * 1024;
    return bytes >= mib && bytes % mib === 0 ? bytes / mib + " MB" : uploadSize(bytes);
  }

  function sameFiles(one, other) {
    return (
      one.length === other.length &&
      one.every(function (file, index) {
        return file === other[index];
      })
    );
  }

  function uploadCheck(field) {
    var limits = uploadLimits(field);
    var files = Array.prototype.slice.call(field.files || []);
    var total = 0;
    var tooLarge = files.filter(function (file) {
      total += file.size;
      return limits.fileBytes && file.size > limits.fileBytes;
    });
    var message = "";
    if (limits.files && limits.already && files.length && limits.already + files.length > limits.files) {
      message =
        "Vormil on juba " +
        limits.already +
        " faili ja valitud on veel " +
        files.length +
        "; korraga saab lisada kuni " +
        limits.files +
        ". Kustuta " +
        (limits.already + files.length - limits.files) +
        " faili või lisa need hiljem eraldi. Midagi ei saadetud ja vormi sisu on alles.";
    } else if (limits.files && files.length > limits.files) {
      message =
        "Valitud on " +
        files.length +
        " faili, korraga saab saata kuni " +
        limits.files +
        ". Kustuta " +
        (files.length - limits.files) +
        " faili või lisa need hiljem eraldi. Midagi ei saadetud ja vormi sisu on alles.";
    } else if (limits.totalBytes && total > limits.totalBytes) {
      message =
        "Valitud failid on kokku " +
        uploadSize(total) +
        ", ühe saatmise kogumaht on kuni " +
        limitSize(limits.totalBytes) +
        ". Kustuta mõni fail või lisa need hiljem eraldi. Midagi ei saadetud ja vormi sisu on alles.";
    }
    var server = field.uploadServerRefusal;
    if (server && sameFiles(server.files, files)) {
      message = message || server.text;
    } else {
      field.uploadServerRefusal = null;
    }
    return {
      files: files,
      tooLarge: tooLarge,
      blocked: !!message,
      held: !!message || tooLarge.length > 0,
      message: message,
      limits: limits,
    };
  }

  function removeUploadFile(field, file) {
    var now = Array.prototype.slice.call(field.files || []);
    var titles = typedUploadTitles(field);
    var keep = [];
    var keptTitles = [];
    now.forEach(function (other, index) {
      if (other !== file) {
        keep.push(other);
        keptTitles.push(titles[index]);
      }
    });
    setUploadFiles(field, keep, keptTitles.length === keep.length ? keptTitles : null);
  }

  function uploadRefusalAnchor(field) {
    var zone = uploadZoneOf(field);
    if (!zone) {
      return field.closest("label, .field") || field;
    }
    var next = zone.nextElementSibling;
    return next && next.hasAttribute("data-upload-queue") ? next : zone;
  }

  function showUploadRefusal(field, check) {
    var box = field.uploadRefusalBox;
    if (!check.held) {
      if (box && box.parentNode) {
        box.parentNode.removeChild(box);
      }
      field.uploadRefusalBox = null;
      field.removeAttribute("data-upload-held");
      if (field.setCustomValidity) {
        field.setCustomValidity("");
      }
      return;
    }
    if (!box || !box.parentNode) {
      box = document.createElement("div");
      box.className = "uploadrefusal";
      box.setAttribute("data-upload-refusal", "");
      box.setAttribute("role", "alert");
      box.tabIndex = -1;
      var anchor = uploadRefusalAnchor(field);
      anchor.parentNode.insertBefore(box, anchor.nextSibling);
      field.uploadRefusalBox = box;
    }
    box.textContent = "";
    var lead = document.createElement("p");
    lead.className = "uploadrefusal__lead";
    var max = limitSize(check.limits.fileBytes);
    if (check.message) {
      lead.textContent = check.message;
    } else if (check.tooLarge.length === 1) {
      lead.textContent =
        "See fail on suurem kui lubatud " +
        max +
        ". Salvestada saab siis, kui see on eemaldatud või väiksemaga asendatud.";
    } else {
      lead.textContent =
        check.tooLarge.length +
        " faili on suuremad kui lubatud " +
        max +
        ". Salvestada saab siis, kui need on eemaldatud või väiksematega asendatud.";
    }
    box.appendChild(lead);
    if (check.tooLarge.length) {
      var list = document.createElement("ul");
      list.className = "uploadrefusal__files";
      check.tooLarge.forEach(function (file) {
        var row = document.createElement("li");
        row.className = "uploadrefusal__file";
        row.setAttribute("data-upload-rejected", file.name);
        var name = document.createElement("span");
        name.className = "uploadrefusal__name";
        name.textContent = file.name;
        row.appendChild(name);
        var why = document.createElement("span");
        why.className = "uploadrefusal__why";
        why.textContent = uploadSize(file.size) + " — lubatud kuni " + max;
        row.appendChild(why);
        if (canTransfer) {
          var remove = document.createElement("button");
          remove.type = "button";
          remove.className = "quietbutton uploadrefusal__remove";
          remove.textContent = "Kustuta";
          remove.setAttribute("aria-label", "Kustuta liiga suur fail " + file.name);
          remove.addEventListener("click", function () {
            removeUploadFile(field, file);
          });
          row.appendChild(remove);
        }
        list.appendChild(row);
      });
      box.appendChild(list);
    }
    if (!canTransfer) {
      var again = document.createElement("p");
      again.textContent = "Vali failid uuesti, ilma liiga suurte või liigsete failideta.";
      box.appendChild(again);
    }
    field.setAttribute("data-upload-held", "");
    if (field.setCustomValidity) {
      field.setCustomValidity(lead.textContent);
    }
  }

  /* Capture phase on the document, so it runs before HTMX's own `submit`
     listener on the form: a held form is neither posted nor swapped. */
  document.addEventListener(
    "submit",
    function (event) {
      var form = event.target;
      if (!form || !form.querySelectorAll) {
        return;
      }
      var first = null;
      Array.prototype.forEach.call(form.querySelectorAll("input[type=file]"), function (field) {
        if (field.disabled) {
          return;
        }
        var check = uploadCheck(field);
        showUploadRefusal(field, check);
        if (check.held && !first) {
          first = field.uploadRefusalBox;
        }
      });
      if (first) {
        event.preventDefault();
        event.stopImmediatePropagation();
        first.scrollIntoView({ block: "center" });
        first.focus({ preventScroll: true });
      }
    },
    true
  );

  window.JuristidUploads = {
    check: uploadCheck,
    show: function (field) {
      showUploadRefusal(field, uploadCheck(field));
    },
    /* A staging 413's own sentence, held against exactly these files until the
       selection changes. Nothing is resent by itself. */
    refuse: function (field, text) {
      field.uploadServerRefusal = {
        files: Array.prototype.slice.call(field.files || []),
        text: text,
      };
      showUploadRefusal(field, uploadCheck(field));
    },
    /* Files the page had to let go of without sending them (QA-02 review A3):
       the browser could not keep them in the selection once the rest was
       staged. Named here until the person chooses files again, so none of them
       is lost without a word. */
    dropped: function (field, files) {
      showUploadRefusal(field, uploadCheck(field));
      var box = field.uploadDroppedBox;
      if (!box || !box.parentNode) {
        box = document.createElement("div");
        box.className = "uploadrefusal";
        box.setAttribute("data-upload-dropped", "");
        box.setAttribute("role", "alert");
        box.tabIndex = -1;
        var anchor = uploadRefusalAnchor(field);
        anchor.parentNode.insertBefore(box, anchor.nextSibling);
        field.uploadDroppedBox = box;
        /* The input is empty from here on, so the next selection that brings
           files is the person choosing again. */
        field.addEventListener("change", function clear() {
          if (!field.files || !field.files.length) {
            return;
          }
          field.removeEventListener("change", clear);
          if (box.parentNode) {
            box.parentNode.removeChild(box);
          }
          field.uploadDroppedBox = null;
        });
      }
      box.textContent = "";
      var lead = document.createElement("p");
      lead.className = "uploadrefusal__lead";
      lead.textContent =
        files.length === 1
          ? "Seda faili ei lisatud ja see ei ole enam valikus. Kui soovid selle lisada, vali see uuesti."
          : "Neid " +
            files.length +
            " faili ei lisatud ja need ei ole enam valikus. Kui soovid need lisada, vali need uuesti.";
      box.appendChild(lead);
      var list = document.createElement("ul");
      list.className = "uploadrefusal__files";
      files.forEach(function (file) {
        var row = document.createElement("li");
        row.className = "uploadrefusal__file";
        row.setAttribute("data-upload-dropped-file", file.name);
        var name = document.createElement("span");
        name.className = "uploadrefusal__name";
        name.textContent = file.name;
        row.appendChild(name);
        var limits = uploadLimits(field);
        if (limits.fileBytes && file.size > limits.fileBytes) {
          var why = document.createElement("span");
          why.className = "uploadrefusal__why";
          why.textContent = uploadSize(file.size) + " — lubatud kuni " + limitSize(limits.fileBytes);
          row.appendChild(why);
        }
        list.appendChild(row);
      });
      box.appendChild(list);
    },
  };

  function renderUploadQueue(field) {
    var list = uploadQueueOf(field);
    if (!list) {
      return;
    }
    list.textContent = "";
    var files = Array.prototype.slice.call(field.files || []);
    if (list.hasAttribute("data-upload-queue-hidden") || !files.length) {
      list.hidden = true;
      return;
    }
    list.hidden = false;
    var kept = field.uploadQueueTitles || [];
    field.uploadQueueTitles = null;
    var tooLarge = uploadCheck(field).tooLarge;
    files.forEach(function (file, index) {
      var row = document.createElement("li");
      /* Inside Uus teema's dropzone list the row is also that list's own row
         kind, so the list reads as one list whatever filled it. */
      row.className = list.classList.contains("dropzone__list")
        ? "uploadqueue__row dropzone__file"
        : "uploadqueue__row";

      var title = typeof kept[index] === "string" && kept[index] ? kept[index] : file.name;
      row.appendChild(titleEditFor(field.name + "__pealkiri", title, file.name));

      var size = document.createElement("span");
      size.className = "uploadqueue__size";
      size.textContent = uploadSize(file.size);
      row.appendChild(size);

      if (tooLarge.indexOf(file) !== -1) {
        /* Refused beside the file itself, with the limit (QA01-N3). */
        row.classList.add("uploadqueue__row--rejected");
        var why = document.createElement("span");
        why.className = "uploadqueue__reason";
        why.textContent = "liiga suur, lubatud kuni " + limitSize(uploadLimits(field).fileBytes);
        row.appendChild(why);
      }

      if (canTransfer) {
        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "quietbutton uploadqueue__remove";
        remove.textContent = "×";
        remove.title = "Kustuta fail";
        remove.setAttribute("aria-label", "Kustuta fail " + file.name);
        remove.addEventListener("click", function () {
          var others = function (unused, other) {
            return other !== index;
          };
          setUploadFiles(field, files.filter(others), typedUploadTitles(field).filter(others));
        });
        row.appendChild(remove);
      }
      list.appendChild(row);
    });
  }

  /* ---- `Tehtud` on a waiting round -------------------------------------
   * Opens the one `Lisa tagasiside` form — `+ Kaasamine`, then its second
   * choice — with this round chosen, and puts the caret in it. The same form
   * `LISA TEEMALE` offers, not a second one (owner's round, 2026-10-07).
   *
   * **Only a form that can name the round.** `Tehtud` promises that the save
   * answers this round and ends its wait. A form on the page that has no
   * `Seotud kaasamine`, or does not offer this round, would save the answer
   * standalone and leave the wait open, with nothing on the page saying so
   * (2026-10-17 audit, JQA-002). Then the click is left to the link itself:
   * the server's `?ava=tagasiside&kaasamine=…` opens the form with the round
   * chosen (docs/adr/0168 §2). A draft is not normally on such a form — the
   * panel's `data-draft-state` keeps one written against other rounds from
   * being carried — so this is the guard behind that, not the usual path.
   */
  function offersRound(select, id) {
    return Array.prototype.some.call(select.options, function (option) {
      return option.value === id;
    });
  }

  document.addEventListener("click", function (event) {
    var opener = event.target.closest ? event.target.closest("[data-open-feedback]") : null;
    if (!opener) {
      return;
    }
    var launcher = document.getElementById("lisa-kaasamine-valik");
    var mode = document.getElementById("kaasamine-tagasiside-valik");
    var panel = document.getElementById("kaasamine-tagasiside");
    var round = panel && panel.querySelector("select[name=engagement]");
    var id = opener.getAttribute("data-open-feedback") || "";
    if (!launcher || !mode || !round || !id || !offersRound(round, id)) {
      return;
    }
    event.preventDefault();
    [launcher, mode].forEach(function (radio) {
      if (!radio.checked) {
        radio.checked = true;
        radio.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    round.value = id;
    round.dispatchEvent(new Event("change", { bubbles: true }));
    panel.scrollIntoView({ block: "center" });
    var first = panel.querySelector("textarea, input[type=text]");
    if (first) {
      first.focus({ preventScroll: true });
    }
  });

  /* ---- A structured step opens its canonical form (docs/adr/0168) -------
   * `Alusta` beside «Kaasa liikmeid / küsi tagasisidet», «Saada Koja arvamus»
   * or «Koosta kodulehe ülevaade» — and `✓ Tehtud` beside such a step when it
   * is current — opens the `LISA TEEMALE` form that does that work: every
   * level of the launcher chosen, the step named in the form's hidden `samm`
   * and on its «Samm:» line, the form scrolled to and its first field focused.
   * Nothing is written until the form's own `Salvesta`. Without scripting the
   * link is the page with `?ava=…`, which opens the same form on the server.
   */
  function launcherPicks(panel) {
    /* The radios that reveal ``panel``: its own, then each enclosing panel's,
       outermost first so a family is open before its sub-choice. */
    var picks = [];
    var node = panel;
    while (node) {
      var pick = node.id ? document.getElementById(node.id + "-valik") : null;
      if (pick) {
        picks.unshift(pick);
      }
      node = node.parentElement ? node.parentElement.closest("[data-addpanel]") : null;
    }
    return picks;
  }

  function setLaunch(form, stepId, title) {
    var field = form && form.querySelector("[data-launch-step]");
    var note = form && form.querySelector("[data-launch-note]");
    if (field) {
      field.value = stepId || "";
    }
    if (note) {
      var text = note.querySelector("[data-launch-title]");
      if (text) {
        text.textContent = title || "";
      }
      note.hidden = !stepId;
    }
  }

  document.addEventListener("click", function (event) {
    var opener = event.target.closest ? event.target.closest("[data-open-canonical]") : null;
    if (!opener) {
      return;
    }
    var panel = document.getElementById(opener.getAttribute("data-open-canonical"));
    var picks = panel ? launcherPicks(panel) : [];
    if (!panel || !picks.length) {
      return; /* The link's own address opens it on the server instead. */
    }
    event.preventDefault();
    picks.forEach(function (radio) {
      if (!radio.checked) {
        radio.checked = true;
        radio.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    var form = panel.querySelector("form");
    setLaunch(form, opener.getAttribute("data-launch-step"), opener.getAttribute("data-launch-title"));
    panel.scrollIntoView({ block: "center" });
    var first = panel.querySelector(
      "[data-composer-focus], textarea, select, input:not([type=hidden]):not([type=file])"
    );
    if (first) {
      focusQuietly(first);
    }
  });

  /* `Loobu` on the «Samm:» line: the form forgets the step and closes; the
     step stays exactly as it was. Without scripting it is the plain page. */
  document.addEventListener("click", function (event) {
    var cancel = event.target.closest ? event.target.closest("[data-cancel-launch]") : null;
    if (!cancel) {
      return;
    }
    var form = cancel.closest("form");
    var panel = form && form.closest("[data-addpanel]");
    if (!form || !panel) {
      return;
    }
    event.preventDefault();
    var stepId = (form.querySelector("[data-launch-step]") || {}).value || "";
    setLaunch(form, "", "");
    var picks = launcherPicks(panel);
    var outer = picks.length ? picks[0] : null;
    if (outer) {
      outer.checked = false;
      outer.dispatchEvent(new Event("change", { bubbles: true }));
    }
    var back = stepId
      ? document.querySelector('[data-open-canonical][data-launch-step="' + stepId + '"]')
      : null;
    if (back) {
      focusQuietly(back);
    } else if (outer) {
      outer.focus();
    }
  });

  function draggingFiles(event) {
    var types = event.dataTransfer && event.dataTransfer.types;
    return !!types && Array.prototype.indexOf.call(types, "Files") !== -1;
  }

  function markDragover(zone) {
    document.querySelectorAll(".is-dragover, .is-over").forEach(function (other) {
      if (other !== zone) {
        other.classList.remove("is-dragover", "is-over");
      }
    });
    if (zone) {
      zone.classList.add(zone.hasAttribute("data-upload-zone") ? "is-over" : "is-dragover");
    }
  }

  ["dragenter", "dragover"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      if (!draggingFiles(event)) {
        return;
      }
      /* Always: a file let go of anywhere on this application is never handed
         to the browser to open. Only a zone accepts it. */
      event.preventDefault();
      var zone = uploadZoneOf(event.target);
      event.dataTransfer.dropEffect = zone ? "copy" : "none";
      markDragover(zone);
    });
  });
  document.addEventListener("dragleave", function (event) {
    var zone = uploadZoneOf(event.target);
    if (zone && !zone.contains(event.relatedTarget)) {
      zone.classList.remove("is-dragover", "is-over");
    }
  });
  document.addEventListener("drop", function (event) {
    if (!draggingFiles(event)) {
      return;
    }
    event.preventDefault();
    markDragover(null);
    var zone = uploadZoneOf(event.target);
    var field = zone && zone.querySelector("input[type=file]");
    if (field && !field.disabled) {
      addUploadFiles(field, event.dataTransfer.files);
    }
  });
  document.addEventListener("change", function (event) {
    var field = event.target;
    if (!field || field.type !== "file") {
      return;
    }
    if (uploadZoneOf(field)) {
      renderUploadQueue(field);
    }
    showUploadRefusal(field, uploadCheck(field));
  });

  /* ---- Minu töö: J/K move, X completes, Enter opens ----------------------
   * The visible equivalents are all on the row already: the ✓ button, the ⋯
   * menu and the row's own link. The keys are listed on /kiirklahvid/
   * (app/core/keyboard_shortcuts.py), not on the list itself.
   */
  function workRows() {
    /* Not the rows the page's own filter has put away (work-filter.js). */
    return Array.prototype.filter.call(document.querySelectorAll("[data-workrow]"), function (row) {
      return !row.closest("[hidden]");
    });
  }

  /* Marks a row as the selected one. Visual state only: focus is moved by
     `selectRow`, and only J/K call it. A focusin handler that moved focus
     sent every Tab from a row's link to its ⋯ straight back to the link, so a
     keyboard user never got past the first row (audit 2026-10-17 JUX-002). */
  function markRow(rows, index) {
    /* Every row, so one filtered away does not keep an earlier selection. */
    document.querySelectorAll("[data-workrow].is-selected").forEach(function (row) {
      row.classList.remove("is-selected");
    });
    if (rows[index]) {
      rows[index].classList.add("is-selected");
    }
  }

  function selectRow(rows, index) {
    markRow(rows, index);
    var row = rows[index];
    if (!row) {
      return;
    }
    /* The link is what carries the row's accessible name, so focusing it is
       what tells a screen reader where the selection went. `auto` lets the
       browser honour the reader's own reduced-motion setting. */
    var link = row.querySelector("a");
    if (link) {
      link.focus({ preventScroll: true });
    }
    row.scrollIntoView({ block: "nearest", behavior: "auto" });
  }

  function currentIndex(rows) {
    for (var i = 0; i < rows.length; i += 1) {
      if (rows[i].classList.contains("is-selected")) {
        return i;
      }
    }
    return -1;
  }

  document.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || isEditing(event.target)) {
      return;
    }
    var key = event.key.toLowerCase();
    /* J/K/Enter only. `X` went with the ✓ button it pressed: completing a step
       without setting the follow-up is half a transaction, so completion now
       goes through the ⋯ menu to the Matter page, and a shortcut for a control
       that is not on the row is a shortcut that does nothing
       (01-EHITUSJUHIS §3.6). */
    if (key !== "j" && key !== "k" && event.key !== "Enter") {
      return;
    }
    var rows = workRows();
    if (!rows.length) {
      return;
    }
    var index = currentIndex(rows);

    if (key === "j" || key === "k") {
      event.preventDefault();
      var next = index < 0 ? (key === "j" ? 0 : rows.length - 1) : index + (key === "j" ? 1 : -1);
      selectRow(rows, Math.max(0, Math.min(rows.length - 1, next)));
      return;
    }

    if (index < 0) {
      return;
    }
    var row = rows[index];
    /* Only inside the selected row, and only on something that has no Enter
       of its own. Enter on the row link is the browser's own behaviour; on
       the row's ⋯ it opens that menu; on the bell, the theme toggle or any
       other control elsewhere it belongs to that control. A selection left
       behind by an earlier J/K must not turn every later Enter on the page
       into «open that row» (2026-10-25 review, S2). */
    var target = event.target;
    if (!target || !target.closest || !row.contains(target)) {
      return;
    }
    var own = target.closest("a, button, summary, input, select, textarea, [role=button]");
    if (own && own !== row && row.contains(own)) {
      return;
    }
    var open = row.querySelector("a[href]");
    if (open) {
      event.preventDefault();
      open.click();
    }
  });

  /* Clicking or focusing a row makes it the selected one, so the keys carry on
     from wherever the reader actually is. It only marks the row: focus stays
     where Tab or the click put it, so the row's ⋯ and everything after the
     list stay reachable. */
  function bindWorkRows(scope) {
    scope.querySelectorAll("[data-workrow]").forEach(function (row) {
      if (!once(row, "WorkRow")) {
        return;
      }
      row.addEventListener("focusin", function () {
        var rows = workRows();
        markRow(rows, rows.indexOf(row));
      });
    });
  }

  /* ---- One popover open at a time ---------------------------------------
   * The register's Määra menus and the Järgmiseks defer menu are absolutely
   * positioned <details>. Leaving several open stacks two menus over the same
   * rows. Escape closes the one you are in and returns focus to its trigger,
   * which is what every other disclosure in the application does (app.js).
   */
  /* A menu that has to escape a scroll container.

     The register's table lives in `.tablewrap`, which is `overflow-x: auto` so
     a wide table can scroll — and a scroll container clips its absolutely
     positioned descendants in both axes, so an owner menu anchored to a row was
     cut off one line below its trigger. The box is `position: fixed` in the
     stylesheet; this puts it under its trigger and keeps it inside the window.
     With no script it still renders at its static position, which is under the
     trigger — wrong by a few pixels rather than unusable. */
  function place(holder) {
    var menu = holder.querySelector("[data-uxfloat]");
    var trigger = holder.querySelector("summary");
    if (!menu || !trigger) {
      return;
    }
    var anchor = trigger.getBoundingClientRect();
    var margin = 8;
    var mode = menu.getAttribute("data-uxfloat");
    if (mode === "fit" || mode === "fit-start") {
      fit(menu, anchor, margin, mode === "fit-start");
      return;
    }
    menu.style.top = anchor.bottom + 4 + "px";
    var left = Math.min(anchor.left, window.innerWidth - menu.offsetWidth - margin);
    menu.style.left = Math.max(margin, left) + "px";
  }

  /* `data-uxfloat="fit"` — a panel that must stay whole inside the window.

     Dokumendid's row `⋯` (templates/matters/matter_documents.html). Its trigger
     is the last control on the row, at the table's right edge, and the panel
     can be long — an opinion's carries the whole send record — so the plain
     placement above, left edge under the trigger and always downwards, would
     run it off the right of a phone and off the bottom of any window for a row
     low on the screen. A fixed box past the window's edge cannot be scrolled
     to, so this keeps it inside:

     - **end-aligned**: the panel's right edge under the trigger's, then
       clamped to the window with the same 8 px margin;
     - **downwards unless there is more room above**, so the last rows open
       upwards rather than into the bottom edge;
     - **never taller than that room**: the stylesheet caps it and it scrolls
       inside itself, and this lowers the cap further when the room is smaller.

     The panel's own scroll position is kept, because measuring it uncapped
     would otherwise send a reader who had scrolled inside it back to the top
     every time the page moved. */
  /* `data-uxfloat="fit-start"` is the same, start-aligned: the panel's left
     edge under the trigger's, for a trigger that is text read from the left —
     «Menetluse kulg»'s item lines (UX-001), where an end-aligned panel landed at
     the far edge of a wide column, away from the words that opened it. */
  function fit(menu, anchor, margin, start) {
    var gap = 4;
    var kept = menu.scrollTop;
    menu.style.maxHeight = "";
    var below = window.innerHeight - anchor.bottom - gap - margin;
    var above = anchor.top - gap - margin;
    var height = menu.offsetHeight;
    var upward = height > below && above > below;
    var room = Math.max(upward ? above : below, 0);
    if (height > room) {
      menu.style.maxHeight = room + "px";
      height = menu.offsetHeight;
    }
    menu.style.top = (upward ? anchor.top - gap - height : anchor.bottom + gap) + "px";
    var width = menu.offsetWidth;
    var left = Math.min(start ? anchor.left : anchor.right - width, window.innerWidth - width - margin);
    menu.style.left = Math.max(margin, left) + "px";
    menu.scrollTop = kept;
  }

  /* A scroll *inside* a panel moves nothing, so it re-places nothing. */
  function placeOpenPopovers(event) {
    var source = event && event.target;
    if (source && source.closest && source.closest("[data-uxfloat]")) {
      return;
    }
    document.querySelectorAll("details[data-uxpopover][open]").forEach(place);
  }

  function bindExclusivePopovers(scope) {
    scope.querySelectorAll("details[data-uxpopover]").forEach(function (holder) {
      if (!once(holder, "Popover")) {
        return;
      }
      holder.addEventListener("toggle", function () {
        if (!holder.open) {
          return;
        }
        document.querySelectorAll("details[data-uxpopover][open]").forEach(function (other) {
          if (other !== holder) {
            other.open = false;
          }
        });
        place(holder);
      });
      /* A disclosure *inside* the panel — Dokumendid's `Muuda nime`, an
         opinion's `Võta tagasi` confirmation — changes the panel's height, so
         it is placed again: one that opened upwards must grow upwards, not
         down over its own trigger. `toggle` does not bubble; the capture
         phase still reaches the holder. */
      holder.addEventListener(
        "toggle",
        function (event) {
          if (event.target !== holder && holder.open) {
            place(holder);
          }
        },
        true
      );
    });
  }

  /* Capture, so a scroll inside the table moves the menu with its row rather
     than leaving it behind. */
  window.addEventListener("scroll", placeOpenPopovers, true);
  window.addEventListener("resize", placeOpenPopovers);

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || !event.target.closest) {
      return;
    }
    var holder = event.target.closest("details[data-uxpopover][open]");
    if (!holder) {
      return;
    }
    event.preventDefault();
    holder.open = false;
    var trigger = holder.querySelector("summary");
    if (trigger) {
      trigger.focus();
    }
  });

  document.addEventListener("click", function (event) {
    document.querySelectorAll("details[data-uxpopover][open]").forEach(function (holder) {
      if (!holder.contains(event.target)) {
        holder.open = false;
      }
    });
  });

  /* ---- Dokumendid `⋯` → `Muuda nime` -------------------------------------
   * The row's menu is an ordinary popover above; its first command is a nested
   * `<details>` that unfolds the title box inside the floating panel
   * (templates/matters/partials/document_rename_form.html). Two things here,
   * neither of which the command needs in order to work:
   *
   *  - opening it puts the cursor in the box with the old title selected, so
   *    choosing the command and typing the new name are one movement (the
   *    panel is placed again by the popover contract above, because it grew);
   *  - closing the menu by any route (Escape, a click outside, another row's
   *    `⋯`) folds the editor back and resets the box to the saved title, so the
   *    next `⋯` opens a menu, not a half-typed name nobody saved.
   *
   * A click inside the panel — in the box, on `Salvesta` — is inside the
   * `<details>` and never reaches the outside-click close above. Escape in the
   * box closes the editor (app.js, `details form`) and the menu with it (the
   * handler above), and focus lands on `⋯`, the control that opened it.
   */
  function bindDocumentRename(scope) {
    scope.querySelectorAll("details[data-docrename]").forEach(function (editor) {
      if (!once(editor, "DocRename")) {
        return;
      }
      var holder = editor.parentElement && editor.parentElement.closest("details[data-uxpopover]");
      editor.addEventListener("toggle", function () {
        if (!editor.open) {
          return;
        }
        var box = editor.querySelector("input[name=title]");
        if (box) {
          box.focus();
          box.select();
        }
      });
      if (holder) {
        holder.addEventListener("toggle", function () {
          if (holder.open) {
            return;
          }
          editor.open = false;
          var form = editor.querySelector("form");
          if (form) {
            form.reset();
          }
        });
      }
    });
  }

  /* ---- «Salvesta praegune filter vaatena», and «Teemaviide» ----------------
   * The view is the address. The control shows the current canonical URL and
   * offers to copy it; there is no stored view because there is nothing to
   * store — the link is the whole thing (matter_list.html).
   *
   * The same button copies a Teema's reference from the header, where the
   * value is plain text rather than a box (header.html, docs/adr/0150 §4): a
   * field is selected and its value copied, anything else has its text
   * selected and copied, so Ctrl+C works on the selection either way.
   *
   * «Kopeeri link» on a document (`data-copy-href`) copies an address the
   * page already links to — the exact version, through the same authorized
   * route — made absolute against the address the reader is using, so a
   * colleague gets the host and path that work for them too. Nothing is
   * selected: there is no box to select it in.
   */
  /* «Kopeeritud» said aloud as well as shown: the button's new text is not
     announced by itself, so one polite status region, shared by every copy
     control on the page, carries the same word. */
  function announceCopy(said) {
    var region = document.getElementById("kopeeri-teade");
    if (!region) {
      region = document.createElement("span");
      region.id = "kopeeri-teade";
      region.className = "visually-hidden";
      region.setAttribute("role", "status");
      region.setAttribute("aria-live", "polite");
      document.body.appendChild(region);
    }
    region.textContent = "";
    window.setTimeout(function () {
      region.textContent = said;
    }, 50);
  }

  function bindCopyLink(scope) {
    scope.querySelectorAll("[data-copy-from], [data-copy-href]").forEach(function (button) {
      if (!once(button, "Copy")) {
        return;
      }
      button.addEventListener("click", function () {
        var href = button.getAttribute("data-copy-href");
        var field = href ? null : document.getElementById(button.getAttribute("data-copy-from"));
        if (!href && !field) {
          return;
        }
        var isField = !!field && typeof field.select === "function" && "value" in field;
        var text = href
          ? new URL(href, document.baseURI).href
          : isField
            ? field.value
            : (field.textContent || "").trim();
        if (href) {
          /* Nothing on the page holds the address to select. */
        } else if (isField) {
          field.select();
          field.setSelectionRange(0, field.value.length);
        } else {
          var range = document.createRange();
          range.selectNodeContents(field);
          var selection = window.getSelection();
          selection.removeAllRanges();
          selection.addRange(range);
        }
        var done = function () {
          var said =
            button.getAttribute("data-label-done") ||
            (button.hasAttribute("data-copy-icon") ? "Link kopeeritud" : "");
          if (!said) {
            return;
          }
          /* An icon keeps its glyph: «Link kopeeritud» is a tooltip drawn from
             `data-copied` (no box moves) and the shared status region, and the
             `title` says it to a pointer resting there. */
          if (button.hasAttribute("data-copy-icon")) {
            if (!button.hasAttribute("data-title-idle")) {
              button.setAttribute("data-title-idle", button.getAttribute("title") || "");
            }
            /* An icon named by its own `aria-label` (Dokumendid) says it there
               too; one named by `aria-labelledby` (Teema käik) is announced
               through the status region alone. */
            var named = button.hasAttribute("aria-label");
            if (named && !button.hasAttribute("data-aria-idle")) {
              button.setAttribute("data-aria-idle", button.getAttribute("aria-label"));
            }
            window.clearTimeout(button.copyLabelTimer);
            button.setAttribute("data-copied", said);
            button.setAttribute("title", said);
            if (named) {
              button.setAttribute("aria-label", said);
            }
            announceCopy(said);
            button.copyLabelTimer = window.setTimeout(function () {
              button.removeAttribute("data-copied");
              button.setAttribute("title", button.getAttribute("data-title-idle"));
              if (named) {
                button.setAttribute("aria-label", button.getAttribute("data-aria-idle"));
              }
            }, 2000);
            return;
          }
          /* The label to come back to is read once, before the first change:
             a second press inside the two seconds would otherwise take
             «Kopeeritud» for the label and leave it there for good. */
          if (!button.hasAttribute("data-label-idle")) {
            button.setAttribute("data-label-idle", button.textContent);
          }
          window.clearTimeout(button.copyLabelTimer);
          button.textContent = said;
          announceCopy(said);
          button.copyLabelTimer = window.setTimeout(function () {
            button.textContent = button.getAttribute("data-label-idle");
          }, 2000);
        };
        /* Older engines, and any context where the async API is refused. The
           text is selected either way, so Ctrl+C still works — and an address
           with no box of its own gets a momentary one to be selected in. If
           even that copies nothing, the address is shown in a prompt to copy
           by hand: a button that does nothing and says nothing is the one
           outcome this must not have. */
        var legacy = function () {
          var scratch = null;
          var copied = false;
          if (href) {
            scratch = document.createElement("textarea");
            scratch.value = text;
            scratch.setAttribute("readonly", "");
            scratch.style.position = "fixed";
            scratch.style.opacity = "0";
            document.body.appendChild(scratch);
            scratch.select();
          }
          try {
            copied = document.execCommand("copy");
          } catch (error) {
            copied = false;
          }
          if (scratch) {
            scratch.remove();
            button.focus();
          }
          if (copied) {
            done();
          } else if (href) {
            window.prompt("Kopeeri link", text);
          }
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, href ? legacy : function () {});
          return;
        }
        legacy();
      });
    });
  }

  /* ------------------------------------------------------------------
     Aktiivsed teemad — the scoped quick filter.

     A narrowing over rows that are already on the page, not a search: the
     person's whole open portfolio is rendered, so there is nothing to fetch and
     nothing to submit. With scripting off the input simply does nothing and
     every row stays visible, which is the correct fallback for a control whose
     only job is to hide some of them (design handoff, Minu asjad §G).

     Three things it owes the person typing (E-05):
     - **Diacritics fold on both sides.** «zurii» finds «Žürii» and «tahtaeg»
       finds «tähtaeg»: NFD, combining marks dropped, lower case.
     - **A match behind «Näita veel» is shown.** The collapsed `.pw-more`
       opens while the filter holds a match inside it, and returns to how the
       person left it when the box is cleared.
     - **Nothing matching says so** (`data-filter-empty` names the line), so
       an empty list is never mistaken for a page that lost its rows.
     ------------------------------------------------------------------ */
  function foldForFilter(text) {
    var lowered = String(text || "").toLowerCase();
    return lowered.normalize ? lowered.normalize("NFD").replace(/[\u0300-\u036f]/g, "") : lowered;
  }

  /* One matching rule for every row filter (QA26-DUP-08): diacritics folded on
     both sides, and a row stays when it holds **every word** typed, in any
     order: «maks seadus» finds «Seaduse muutmine (maksud)». Minu asjad's band
     filter (static/js/work-filter.js) reads the same two functions, so the two
     boxes on that page cannot answer the same words differently. */
  function filterWords(query) {
    return foldForFilter(query).split(/\s+/).filter(Boolean);
  }

  function rowMatches(text, words) {
    var folded = foldForFilter(text);
    return words.every(function (word) {
      return folded.indexOf(word) !== -1;
    });
  }

  window.JuristidRowFilter = { words: filterWords, matches: rowMatches };

  function bindRowFilter(root) {
    var inputs = root.querySelectorAll("[data-filter-rows]");
    Array.prototype.forEach.call(inputs, function (input) {
      if (input.dataset.filterBound === "1") {
        return;
      }
      input.dataset.filterBound = "1";
      var selector = input.getAttribute("data-filter-rows");
      var emptyId = input.getAttribute("data-filter-empty");
      input.addEventListener("input", function () {
        var words = filterWords(input.value);
        var needle = words.join(" ");
        var groups = document.querySelectorAll(selector);
        var shown = 0;
        Array.prototype.forEach.call(groups, function (group) {
          var matchesHere = 0;
          Array.prototype.forEach.call(group.children, function (row) {
            row.hidden = needle !== "" && !rowMatches(row.textContent, words);
            if (!row.hidden) {
              matchesHere += 1;
            }
          });
          shown += matchesHere;
          var more = group.closest("details.pw-more");
          if (!more) {
            return;
          }
          if (needle !== "") {
            if (!("filterWasOpen" in more.dataset)) {
              more.dataset.filterWasOpen = more.open ? "1" : "0";
            }
            more.open = matchesHere > 0 || more.dataset.filterWasOpen === "1";
          } else if ("filterWasOpen" in more.dataset) {
            more.open = more.dataset.filterWasOpen === "1";
            delete more.dataset.filterWasOpen;
          }
        });
        var empty = emptyId ? document.getElementById(emptyId) : null;
        if (empty) {
          empty.hidden = needle === "" || shown > 0;
        }
      });
    });
  }

  /* ---- `+ Ülevaade / uudis`: what the pasted address is, before the save ----
   * The server answers for the address in the box (`preview_website_overview`):
   * the kind its koda.ee path states, and the koda.ee page's own title. The
   * rules, all of which keep the person's own answers theirs:
   *
   * - an answer for an address that is no longer in the box is dropped — each
   *   request carries a sequence number and the server echoes the address;
   * - the title fills only an empty box, or one still holding the title this
   *   preview put there; a title somebody typed is never replaced;
   * - a known kind is chosen, because the save applies it anyway; an address
   *   that states none un-chooses only a kind this preview chose;
   * - nothing here is required: without scripting, or when the page cannot be
   *   read, the boxes are the boxes and the save decides (docs/adr/0142,
   *   amendment of 2026-10-07). */
  function bindPublicationPreview(scope) {
    scope.querySelectorAll("[data-publication-form]").forEach(function (form) {
      if (!once(form, "PublicationPreview") || !window.fetch || !window.FormData) {
        return;
      }
      var endpoint = form.getAttribute("data-preview-url");
      var address = form.querySelector("input[name=url]");
      var title = form.querySelector("input[name=overview_title]");
      var status = form.querySelector("[data-publication-status]");
      var token = form.querySelector("input[name=csrfmiddlewaretoken]");
      if (!endpoint || !address || !token) {
        return;
      }
      var asked = address.value.trim();
      var sequence = 0;
      var autoTitle = null;
      var autoKind = null;
      var timer = null;

      function say(text) {
        if (!status) {
          return;
        }
        status.textContent = text;
        status.hidden = !text;
      }

      function chooseKind(value) {
        var radios = form.querySelectorAll("input[name=kind]");
        Array.prototype.forEach.call(radios, function (radio) {
          if (value) {
            radio.checked = radio.value === value;
          } else if (autoKind && radio === autoKind) {
            radio.checked = false;
          }
        });
        autoKind = value ? form.querySelector("input[name=kind]:checked") : null;
      }

      function fillTitle(text) {
        if (!title) {
          return;
        }
        var current = title.value.trim();
        if (current && current !== autoTitle) {
          return;
        }
        title.value = text;
        autoTitle = text || null;
      }

      function preview() {
        var value = address.value.trim();
        if (value === asked) {
          return;
        }
        asked = value;
        sequence += 1;
        var mine = sequence;
        if (!/^https?:\/\/\S+$/i.test(value)) {
          chooseKind("");
          fillTitle("");
          say("");
          return;
        }
        say("Loen lehe andmeid…");
        var data = new FormData();
        data.append("url", value);
        data.append("csrfmiddlewaretoken", token.value);
        fetch(endpoint, { method: "POST", body: data, credentials: "same-origin" })
          .then(function (response) {
            return response.ok ? response.json() : null;
          })
          .then(function (answer) {
            if (mine !== sequence) {
              return;
            }
            if (!answer || answer.url !== address.value.trim()) {
              /* Nothing to fill in, and nothing is being read any more. */
              say("");
              return;
            }
            chooseKind(answer.kind || "");
            if (answer.title) {
              fillTitle(answer.title);
            }
            say(answer.title_status === "failed" ? "Pealkirja ei õnnestunud lugeda — kirjuta see ise." : "");
          })
          .catch(function () {
            if (mine === sequence) {
              say("");
            }
          });
      }

      address.addEventListener("change", preview);
      address.addEventListener("paste", function () {
        window.setTimeout(preview, 0);
      });
      address.addEventListener("input", function () {
        window.clearTimeout(timer);
        timer = window.setTimeout(preview, 600);
      });
      Array.prototype.forEach.call(form.querySelectorAll("input[name=kind]"), function (radio) {
        radio.addEventListener("change", function () {
          autoKind = null;
        });
      });
    });
  }

  /* ---- «Nihuta kuupäeva» -----------------------------------------------
   * `Loobu` is a reset button, so with no script it still clears the choice.
   * Here it also folds the control away and returns focus to the command that
   * opened it — and to the row's `⋯` when the control was inside a row menu,
   * so a cancelled shift leaves the reader where they started
   * (templates/matters/partials/date_shift_form.html).
   */
  function bindDateShift(scope) {
    /* Opening the control inside a calendar day that hover opened pins that
       day, as a click on it would: the form must not fold away when the
       pointer drifts while somebody is choosing. */
    scope.querySelectorAll("details[data-dateshift]").forEach(function (holder) {
      if (!once(holder, "DateShiftPin")) {
        return;
      }
      holder.addEventListener("toggle", function () {
        var day = holder.open && holder.parentElement && holder.parentElement.closest("details[data-wcal-hovered]");
        if (day) {
          day.removeAttribute("data-wcal-hovered");
        }
      });
    });
    scope.querySelectorAll("[data-dateshift-cancel]").forEach(function (button) {
      if (!once(button, "DateShiftCancel")) {
        return;
      }
      button.addEventListener("click", function () {
        var holder = button.closest("details[data-dateshift]");
        if (!holder) {
          return;
        }
        holder.open = false;
        var menu = holder.parentElement && holder.parentElement.closest("details");
        var target = menu ? menu.querySelector("summary") : holder.querySelector("summary");
        if (menu) {
          menu.open = false;
        }
        if (target) {
          target.focus();
        }
      });
    });
  }

  /* ---- Kalender (Minu asjad) -------------------------------------------
   * The calendar's days and weeks are ordinary popovers (`data-uxpopover`
   * above): click, Enter, Space and a tap open them; Escape and a click
   * outside close them. Two things are added here, neither needed to use it:
   *
   *  - a pointer that rests on a day or a week opens its popover, and leaving
   *    closes it again unless the popover was opened by a click or holds
   *    focus — hover is a shortcut to what the click shows, never the only way;
   *  - the panel (`data-wcal-panel`) takes focus when it arrives, keeps Tab
   *    inside itself, and Escape or a click on the backdrop follows its own
   *    «Sulge» link, so closing is the same request as the visible control
   *    (templates/matters/partials/work_calendar.html);
   *  - inside the panel a click (or Enter, or Space) on a busy day lists that
   *    day under the calendars (`data-wcal-daydetail`) instead of opening its
   *    popover, and a second click on the same day folds the list away. Hover
   *    still opens the popover. The list is a copy of the popover's entries
   *    without «Nihuta kuupäeva», whose form ids must stay unique; that
   *    control is still in the day's popover (owner's review of 2026-10-30).
   */
  function bindCalendar(scope) {
    var hoverable = window.matchMedia && window.matchMedia("(hover: hover)").matches;
    scope.querySelectorAll("[data-wcal] details[data-uxpopover]").forEach(function (holder) {
      if (!hoverable || !once(holder, "CalendarHover")) {
        return;
      }
      var timer = null;
      holder.addEventListener("mouseenter", function () {
        window.clearTimeout(timer);
        if (holder.open) {
          return;
        }
        /* A day the reader chose by click stays open: hovering past another
           busy day does not take it away. */
        if (document.querySelector("[data-wcal] details[data-uxpopover][open]:not([data-wcal-hovered])")) {
          return;
        }
        timer = window.setTimeout(function () {
          holder.setAttribute("data-wcal-hovered", "");
          holder.open = true;
        }, 150);
      });
      holder.addEventListener("mouseleave", function () {
        window.clearTimeout(timer);
        if (!holder.hasAttribute("data-wcal-hovered")) {
          return;
        }
        timer = window.setTimeout(function () {
          if (holder.contains(document.activeElement)) {
            return;
          }
          holder.removeAttribute("data-wcal-hovered");
          holder.open = false;
        }, 200);
      });
      /* A click on a hover-opened day keeps it open: it is now chosen. */
      holder.querySelector("summary").addEventListener("click", function (event) {
        if (holder.hasAttribute("data-wcal-hovered") && holder.open) {
          event.preventDefault();
          holder.removeAttribute("data-wcal-hovered");
        }
      });
      holder.addEventListener("toggle", function () {
        if (!holder.open) {
          holder.removeAttribute("data-wcal-hovered");
        }
      });
    });

    var panels = [];
    if (scope.matches && scope.matches("[data-wcal-panel]")) {
      panels.push(scope);
    }
    scope.querySelectorAll("[data-wcal-panel]").forEach(function (panel) {
      panels.push(panel);
    });
    panels.forEach(function (panel) {
      if (!once(panel, "CalendarPanel")) {
        return;
      }
      var close = panel.querySelector("[data-wcal-closelink]");
      var backdrop = panel.parentElement && panel.parentElement.querySelector("[data-wcal-close]");
      if (backdrop && close) {
        backdrop.addEventListener("click", function () {
          close.click();
        });
      }
      panel.addEventListener("keydown", function (event) {
        /* An open day or week inside the panel takes Escape first: the
           popover contract closes it and returns focus to its day. */
        var popover = event.target.closest && event.target.closest("details[data-uxpopover][open]");
        if (event.key === "Escape" && popover && panel.contains(popover)) {
          return;
        }
        if (event.key === "Escape" && !event.defaultPrevented && close) {
          event.preventDefault();
          close.click();
          return;
        }
        if (event.key !== "Tab") {
          return;
        }
        var focusables = Array.prototype.filter.call(
          panel.querySelectorAll("a[href], button:not([disabled]), summary, [tabindex='0']"),
          function (node) {
            return node.offsetParent !== null || node === document.activeElement;
          }
        );
        if (!focusables.length) {
          return;
        }
        var first = focusables[0];
        var last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      });
      var detail = panel.querySelector("[data-wcal-daydetail]");
      if (detail) {
        panel.addEventListener("click", function (event) {
          var summary = event.target.closest && event.target.closest("summary.wcal__daybtn");
          if (!summary || !panel.contains(summary)) {
            return;
          }
          var day = summary.parentElement;
          var pop = day && day.querySelector(":scope > .wcal__pop");
          if (!pop) {
            return;
          }
          event.preventDefault();
          day.removeAttribute("data-wcal-hovered");
          day.open = false;
          var again = day.classList.contains("is-selected") && !detail.hidden;
          panel.querySelectorAll(".wcal__day.is-selected").forEach(function (node) {
            node.classList.remove("is-selected");
          });
          detail.textContent = "";
          if (again) {
            detail.hidden = true;
            return;
          }
          var copy = pop.cloneNode(true);
          copy.querySelectorAll("details[data-dateshift]").forEach(function (node) {
            node.remove();
          });
          while (copy.firstChild) {
            detail.appendChild(copy.firstChild);
          }
          day.classList.add("is-selected");
          detail.hidden = false;
          if (detail.scrollIntoView) {
            detail.scrollIntoView({ block: "nearest" });
          }
        });
      }
      var title = panel.querySelector("#wcal-panel-title");
      if (title) {
        title.focus();
      }
    });
  }

  /* ---- `Menetluse kulg` date editor: one answer, four controls ------------
   * The rail step's `Täpsus` controls are separate inputs (period_composer.html,
   * pure CSS shows the chosen one). Here the answer last *typed* is carried into
   * the others: a day into `Kuu`, `Kvartal` and `Aasta`, a month into its
   * quarter, so switching the chip shows the period of what was just entered
   * rather than today's. Switching a chip changes no value, and an emptied or
   * unreadable day carries nothing. The day is read in the three formats the
   * server accepts (`d.m.yyyy`, `d.m.yy`, `yyyy-mm-dd`, app/core/dates.py).
   * Only forms that opt in with `data-period-follow="<prefix>"` — the shared
   * composer elsewhere is untouched
   * (templates/matters/partials/rail_step_date_form.html).
   */
  function readDay(text) {
    var value = (text || "").trim();
    var dotted = /^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$/.exec(value);
    if (dotted) {
      var y = parseInt(dotted[3], 10);
      /* A two-digit year as the server reads it (app/core/dates
         parse_estonian_date, QA26-DUP-06): always this century, so the period
         shown is the one a day saved would be in. */
      if (dotted[3].length === 2) {
        y += 2000;
      }
      return { month: parseInt(dotted[2], 10), year: y };
    }
    var iso = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(value);
    if (iso) {
      return { month: parseInt(iso[2], 10), year: parseInt(iso[1], 10) };
    }
    return null;
  }

  function bindPeriodFollow(scope) {
    scope.querySelectorAll("form[data-period-follow]").forEach(function (form) {
      if (!once(form, "PeriodFollow")) {
        return;
      }
      var prefix = form.getAttribute("data-period-follow");
      function field(name) {
        return form.querySelector("[name='" + prefix + "_" + name + "']");
      }
      var day = field("date");
      var month = field("month");
      var quarter = field("quarter");
      var year = field("year");
      function put(control, value) {
        if (control) {
          control.value = value;
        }
      }
      function quarterOf(m) {
        return String(Math.floor((m - 1) / 3) + 1);
      }
      if (day) {
        var fromDay = function () {
          var read = readDay(day.value);
          if (!read || read.month < 1 || read.month > 12) {
            return;
          }
          put(month, String(read.month));
          put(quarter, quarterOf(read.month));
          put(year, String(read.year));
        };
        /* Typed, or written by the date picker (which fires `change`). */
        day.addEventListener("input", fromDay);
        day.addEventListener("change", fromDay);
      }
      if (month) {
        month.addEventListener("change", function () {
          var m = parseInt(month.value, 10);
          if (m >= 1 && m <= 12) {
            put(quarter, quarterOf(m));
          }
        });
      }
    });
  }

  /* Each binder on its own, as in app.js (`safeInit`, docs/adr/0171): one that
     throws is logged under its name and the rest still bind — and the refusal
     focus that follows `bindAll` after a swap still runs. */
  function safeInit(name, init) {
    try {
      init();
    } catch (error) {
      if (window.console && window.console.error) {
        window.console.error("juristid: " + name + " failed", error);
      }
    }
  }

  /* ---- «Majanduspoliitika ülevaade»: drag to reorder (docs/adr/0199) ----
   * templates/reporting/report_builder/_composer.html. A block is dragged by
   * its handle (`data-report-handle`) — not by the whole row, which would make
   * the text in its explanation boxes hard to select. The «↑ Üles» / «↓ Alla»
   * buttons are the keyboard and no-script equivalent, and both end in the
   * same draft: the order the server reads is the order of the `teema`
   * inputs, so moving the block moves its input. A drop asks for a fresh
   * preview through the composer's own «Uuenda eelvaadet» button
   * (`data-report-refresh`), and any change marks the draft as unsaved
   * (`data-report-dirty`, read by app.js before the page is left). */
  var reportDragged = null;

  function markReportDirty(element) {
    var body = element && element.closest ? element.closest("[data-report-body]") : null;
    if (body) {
      body.setAttribute("data-report-dirty", "");
    }
  }

  document.addEventListener("dragstart", function (event) {
    var handle = event.target && event.target.closest ? event.target.closest("[data-report-handle]") : null;
    var block = handle ? handle.closest("[data-report-block]") : null;
    if (!block) {
      return;
    }
    reportDragged = block;
    block.classList.add("is-dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", block.id);
    }
  });

  document.addEventListener("dragover", function (event) {
    if (!reportDragged || !event.target || !event.target.closest) {
      return;
    }
    var over = event.target.closest("[data-report-block]");
    if (!over || over === reportDragged || over.parentNode !== reportDragged.parentNode) {
      return;
    }
    event.preventDefault();
    var box = over.getBoundingClientRect();
    var after = event.clientY > box.top + box.height / 2;
    over.parentNode.insertBefore(reportDragged, after ? over.nextSibling : over);
  });

  document.addEventListener("drop", function (event) {
    if (reportDragged) {
      event.preventDefault();
    }
  });

  document.addEventListener("dragend", function () {
    if (!reportDragged) {
      return;
    }
    var block = reportDragged;
    reportDragged = null;
    block.classList.remove("is-dragging");
    markReportDirty(block);
    var body = block.closest("[data-report-body]");
    var refresh = body ? body.querySelector("[data-report-refresh]") : null;
    if (refresh) {
      refresh.click();
    }
  });

  document.addEventListener("input", function (event) {
    markReportDirty(event.target);
  });

  document.addEventListener("change", function (event) {
    markReportDirty(event.target);
  });

  /* ---- «Menetluse kulg»: an item's popover behaves like a tooltip ---------
   * UX-001 (2026-11-25). The popover is an ordinary `data-uxpopover` — one open
   * at a time, Escape and a click elsewhere close it, placed inside the window
   * and outside the strip's scroll box — and a tap or Enter on its lines opens
   * it as any disclosure opens. This adds what a tooltip also does:
   *
   *  - with a mouse, resting on the item opens it after a moment, and it stays
   *    open while the pointer is on the item or inside the popover (so a link
   *    in it can be reached), closing shortly after it leaves both;
   *  - keyboard focus on its lines opens it, and it closes when focus leaves
   *    the item and its popover;
   *  - a click on lines opened by hovering keeps it open rather than closing
   *    it: the reader asked to read it.
   *
   * A popover opened by a click or a tap is the reader's: leaving does not
   * close it. Touch screens have no hover, so they get the tap alone. */
  /* Escape closes a popover the pointer opened, wherever keyboard focus is: the
   * generic contract above closes only the popover that holds focus, and a
   * tooltip opened by resting the mouse never has it (WCAG 1.4.13; r93 review
   * UI-01). One listener for the page. */
  var railTipEscapeBound = false;
  function bindRailTipEscape() {
    if (railTipEscapeBound) {
      return;
    }
    railTipEscapeBound = true;
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") {
        return;
      }
      document
        .querySelectorAll('details[data-railtip][open][data-railtip-passing="1"]')
        .forEach(function (holder) {
          holder.open = false;
        });
    });
  }

  function bindRailTips(scope) {
    bindRailTipEscape();
    scope.querySelectorAll("details[data-railtip]").forEach(function (holder) {
      if (!once(holder, "RailTip")) {
        return;
      }
      var item = holder.closest(".tl-step") || holder;
      var summary = holder.querySelector("summary");
      var openTimer = null;
      var closeTimer = null;
      var canHover = window.matchMedia && window.matchMedia("(hover: hover)").matches;

      function passing() {
        return holder.getAttribute("data-railtip-passing") === "1";
      }
      function openPassing() {
        if (holder.open) {
          return;
        }
        holder.setAttribute("data-railtip-passing", "1");
        holder.open = true;
      }
      function closePassing() {
        if (holder.open && passing()) {
          holder.open = false;
        }
      }

      if (canHover) {
        item.addEventListener("mouseenter", function () {
          window.clearTimeout(closeTimer);
          openTimer = window.setTimeout(openPassing, 180);
        });
        item.addEventListener("mouseleave", function () {
          window.clearTimeout(openTimer);
          closeTimer = window.setTimeout(closePassing, 250);
        });
      }
      if (summary) {
        summary.addEventListener("click", function (event) {
          // A click decides: a hover still waiting to open must not reopen it
          // after the reader has closed it (the race behind the CI flake).
          window.clearTimeout(openTimer);
          if (holder.open && passing()) {
            event.preventDefault();
            holder.removeAttribute("data-railtip-passing");
          }
        });
        summary.addEventListener("focus", function (event) {
          if (holder.contains(event.relatedTarget)) {
            return;
          }
          if (summary.matches(":focus-visible")) {
            openPassing();
          }
        });
      }
      holder.addEventListener("focusout", function (event) {
        if (!holder.contains(event.relatedTarget)) {
          closePassing();
        }
      });
      holder.addEventListener("toggle", function () {
        if (!holder.open) {
          // Closed by Escape, a click elsewhere or the summary: a pending hover
          // must not open it again under a pointer that has not moved.
          window.clearTimeout(openTimer);
          holder.removeAttribute("data-railtip-passing");
        }
      });
    });
  }

  /* ---- «Menetluse kulg»: a rail longer than its width -------------------
   * UX-001 refinement (2026-11-25). The strip scrolls itself; this says when
   * there is more on either side and lets every input reach it: the holder gets
   * `data-more-left` / `data-more-right` (a soft edge in the stylesheet) and the
   * matching ‹ / › button is shown, which moves it by most of a width; while it
   * overflows the strip itself takes `tabindex="0"`, so arrow keys scroll it.
   * A strip that fits — every vertical phone rail included — shows nothing. */
  function bindRailScroll(scope) {
    scope.querySelectorAll("[data-tlscroll]").forEach(function (holder) {
      if (!once(holder, "RailScroll")) {
        return;
      }
      var strip = holder.querySelector(".tl-strip");
      var prev = holder.querySelector("[data-tlscroll-prev]");
      var next = holder.querySelector("[data-tlscroll-next]");
      if (!strip || !prev || !next) {
        return;
      }
      function update() {
        var overflow = strip.scrollWidth > strip.clientWidth + 1;
        var left = overflow && strip.scrollLeft > 1;
        var right = overflow && strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1;
        holder.toggleAttribute("data-more-left", left);
        holder.toggleAttribute("data-more-right", right);
        prev.hidden = !left;
        next.hidden = !right;
        if (overflow) {
          strip.setAttribute("tabindex", "0");
        } else {
          strip.removeAttribute("tabindex");
        }
      }
      function move(direction) {
        strip.scrollBy({ left: direction * strip.clientWidth * 0.8, behavior: "smooth" });
      }
      prev.addEventListener("click", function () {
        move(-1);
      });
      next.addEventListener("click", function () {
        move(1);
      });
      strip.addEventListener("scroll", update, { passive: true });
      if (typeof window.ResizeObserver === "function") {
        new window.ResizeObserver(update).observe(strip);
      } else {
        window.addEventListener("resize", update);
      }
      update();
    });
  }

  function bindAll(scope) {
    var root = scope && scope.querySelectorAll ? scope : document;
    [
      bindPublicationPreview,
      bindQuickDates,
      bindAddPanels,
      bindFileDrop,
      bindWorkRows,
      bindExclusivePopovers,
      bindRailTips,
      bindRailScroll,
      bindDocumentRename,
      bindCopyLink,
      bindRowFilter,
      bindDateShift,
      bindCalendar,
      bindPeriodFollow,
    ].forEach(function (binder) {
      safeInit(binder.name, function () {
        binder(root);
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindAll(document);
  });

  /* Once, on the way in — and deliberately not inside `bindAll`, which also
     runs after every HTMX swap. Re-opening the composer on each swap would
     reopen a box the reader had just closed. See the note above for why this
     waits for `load` rather than joining the handler above. */
  window.addEventListener("load", arriveAtNextStep);

  /* A refused full-page POST — `Uus teema`, `Muuda teemat` — arrives as an
     ordinary render, so there is no swap to hang this off. Registered after
     `arriveAtNextStep` and on the same event, so that on the rare page which is
     both a refusal and a fragment arrival the refusal wins: the reader followed
     a link, but the save they pressed did not happen, and that is the more
     urgent of the two things to look at.

     On `load` rather than `DOMContentLoaded` for the reason spelled out above
     `arriveAtNextStep` — the browser's own fragment focusing steps run in
     between and would undo it. Pages with no error are untouched, because
     `focusFirstRefusal` returns without doing anything when it finds none. */
  window.addEventListener("load", function () {
    focusFirstRefusal(document);
  });

  /* ---- Back to the row a full-page row action came from ------------------
   * «Lisa meeldetuletus» in a Minu asjad row's ⋯ menu is an ordinary POST: the
   * answer is the whole list again, and focus started at the top of a long
   * page (A11Y-16). The row's own key goes into `sessionStorage` on the way
   * out, and on the way back the row's ⋯ is focused — once, on the same path,
   * within a minute. Nothing is drawn differently; a page loaded any other way
   * is untouched. `sessionStorage` may be unavailable, and then nothing
   * happens at all.
   */
  var ROW_RETURN_KEY = "juristid-row-return";

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form.remindform")) {
      return;
    }
    var row = form.closest("[data-row-key]");
    if (!row) {
      return;
    }
    try {
      window.sessionStorage.setItem(
        ROW_RETURN_KEY,
        JSON.stringify({
          key: row.getAttribute("data-row-key"),
          path: window.location.pathname,
          at: Date.now()
        })
      );
    } catch (error) {
      /* Storage refused: the save still goes ahead, focus starts at the top. */
    }
  });

  window.addEventListener("load", function () {
    var stored = null;
    try {
      stored = JSON.parse(window.sessionStorage.getItem(ROW_RETURN_KEY) || "null");
      window.sessionStorage.removeItem(ROW_RETURN_KEY);
    } catch (error) {
      return;
    }
    if (!stored || stored.path !== window.location.pathname || Date.now() - stored.at > 60000) {
      return;
    }
    var rows = document.querySelectorAll("[data-row-key]");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].getAttribute("data-row-key") === stored.key) {
        var trigger = rows[i].querySelector(".rowmenu__trigger");
        if (trigger) {
          /* A row past the list's first rows sits in «Näita veel», closed again
             after the reload: focus cannot reach into a closed fold, so the
             folds around the row open first, as the reader had them. */
          for (var fold = rows[i].parentElement; fold; fold = fold.parentElement) {
            if (fold.tagName === "DETAILS" && !fold.open) {
              fold.open = true;
            }
          }
          trigger.focus();
        }
        return;
      }
    }
  });

  /* ---- Monitooring «Seo»: Enter means «Seo» ------------------------------
   * The field sits in a form whose first button is «Uus teema», so a plain
   * Enter in it would open Uus teema instead of linking the draft. Enter clicks
   * the field's own «Seo»; Escape closes the list of matching Teemad
   * (templates/register_watch/_candidate.html). */
  document.addEventListener("keydown", function (event) {
    var field = event.target;
    if (!field || !field.classList || !field.classList.contains("regwatch__teema-input")) {
      return;
    }
    if (event.key === "Enter") {
      var attach = field.closest(".regwatch__attach");
      var link = attach ? attach.querySelector('button[value="seo"]') : null;
      if (link) {
        event.preventDefault();
        link.click();
      }
    } else if (event.key === "Escape") {
      var list = document.getElementById(field.getAttribute("aria-controls") || "");
      if (list) {
        list.innerHTML = "";
      }
    }
  });

  /* ---- An empty required box says so in Estonian -----------------------
   * The browser's own bubble speaks the browser's language (KO 22.12.2026).
   * Only for a box left empty: every other refusal is the server's sentence.
   * Cleared as soon as the box is touched, or the next check would still find
   * the old message there. */
  var MISSING_TEXT = "Täida see väli.";
  var MISSING_TITLE = "Kirjuta pealkiri.";

  document.addEventListener(
    "invalid",
    function (event) {
      var field = event.target;
      if (field && field.setCustomValidity && field.validity && field.validity.valueMissing) {
        field.setCustomValidity(field.name === "title" ? MISSING_TITLE : MISSING_TEXT);
        field.setAttribute("data-missing-said", "");
      }
    },
    true
  );
  ["input", "change", "click"].forEach(function (name) {
    document.addEventListener(
      name,
      function (event) {
        var target = event.target;
        var form = target && (target.form || (target.closest && target.closest("form")));
        (form ? form.querySelectorAll("[data-missing-said]") : []).forEach(function (field) {
          field.setCustomValidity("");
          field.removeAttribute("data-missing-said");
        });
      },
      true
    );
  });

  /* ---- «Failid teemata»: selection ------------------------------------
   * templates/submissions/loose_files.html. The first tick opens the bar with
   * «Seo teemaga»; the head's box ticks the page. */
  (function () {
    var root = document.querySelector("[data-looseselect]");
    var bar = root && root.querySelector("[data-looseselect-bar]");
    if (!bar) {
      return;
    }
    var page = root.querySelector("[data-looseselect-page]");

    function rows() {
      return Array.prototype.slice.call(root.querySelectorAll("[data-looseselect-row]"));
    }

    function sync() {
      var all = rows();
      var ticked = all.filter(function (row) {
        return row.checked;
      }).length;
      bar.hidden = ticked === 0;
      root.querySelector("[data-looseselect-count]").textContent = String(ticked);
      page.checked = ticked === all.length;
      page.indeterminate = ticked > 0 && ticked < all.length;
    }

    function tickAll(on) {
      rows().forEach(function (row) {
        row.checked = on;
      });
      sync();
    }

    root.addEventListener("change", function (event) {
      if (event.target === page) {
        tickAll(page.checked);
      } else if (event.target.hasAttribute("data-looseselect-row")) {
        sync();
      }
    });
    root.querySelector("[data-looseselect-clear]").addEventListener("click", function () {
      tickAll(false);
    });
    /* A browser keeps the ticks through a reload and «back». */
    window.addEventListener("pageshow", sync);
    sync();
  })();

  /* ---- Teemad: selection ----------------------------------------------
   * The register's ticks (UI cleanup item 16, KO 16.12.2026;
   * templates/matters/partials/register_results.html). Every row tick belongs
   * to `form#regselect`; this keeps the count, the bar and the page tick in
   * step with them:
   *
   *  - anything ticked: the bar replaces the count row and the head's ⤓/🔧
   *    step aside (`.is-selecting`);
   *  - the whole page ticked and more rows in the narrowing: «Vali kõik N»;
   *    choosing it sends `koik` instead of the ids, and unticking any row
   *    takes it back;
   *  - «Anna üle…» opens «Kellele» in place; «Tühista valik» clears it all.
   *
   * What is ticked is kept while the reader sorts or turns the page of one
   * narrowing, and forgotten with another filter, another search or a hand-over
   * (KO 22.12.2026). `sessionStorage` holds the ids; a tick on a page not shown
   * now goes with the form as a hidden field. Without it a new page starts
   * with nothing ticked, as before. */
  var REGSELECT_KEY = "regselect";

  function regselectRoot(node) {
    return node && node.closest ? node.closest("[data-regselect]") : null;
  }

  function regselectNarrowing(root) {
    var field = root.querySelector("input[name=paring]");
    var params = new URLSearchParams(field ? field.value : "");
    ["jarjestus", "leht", "kaupa"].forEach(function (name) {
      params.delete(name);
    });
    params.sort();
    return params.toString();
  }

  function regselectStored() {
    try {
      return JSON.parse(window.sessionStorage.getItem(REGSELECT_KEY) || "null");
    } catch (error) {
      return null;
    }
  }

  function regselectStore(value) {
    try {
      if (value) {
        window.sessionStorage.setItem(REGSELECT_KEY, JSON.stringify(value));
      } else {
        window.sessionStorage.removeItem(REGSELECT_KEY);
      }
    } catch (error) {
      /* Nothing is kept from page to page then. */
    }
  }

  /* The ticks of the other pages, as the hidden fields the form sends. */
  function regselectElsewhere(root) {
    return Array.prototype.slice.call(root.querySelectorAll("input[data-regselect-elsewhere]"));
  }

  function regselectRemember(root) {
    var flag = root.querySelector("[data-regselect-all-flag]");
    var ids = regselectElsewhere(root).map(function (field) {
      return field.value;
    });
    root.querySelectorAll("input[data-regselect-row]:checked").forEach(function (row) {
      ids.push(row.value);
    });
    var all = Boolean(flag && flag.value === "1");
    regselectStore(
      ids.length || all ? { narrowing: regselectNarrowing(root), ids: ids, all: all } : null
    );
  }

  function regselectForget(root) {
    regselectElsewhere(root).forEach(function (field) {
      field.remove();
    });
  }

  function regselectRestore(root) {
    var form = root.querySelector("#regselect");
    var stored = regselectStored();
    if (!form || !stored || !Array.isArray(stored.ids)) {
      return;
    }
    if (stored.narrowing !== regselectNarrowing(root)) {
      regselectStore(null);
      return;
    }
    var flag = root.querySelector("[data-regselect-all-flag]");
    if (flag) {
      flag.value = stored.all ? "1" : "";
    }
    var here = {};
    root.querySelectorAll("input[data-regselect-row]").forEach(function (row) {
      here[row.value] = true;
      row.checked = Boolean(stored.all) || stored.ids.indexOf(row.value) >= 0;
    });
    regselectForget(root);
    stored.ids.forEach(function (id) {
      if (!here[id]) {
        var field = document.createElement("input");
        field.type = "hidden";
        field.name = "teemad";
        field.value = id;
        field.setAttribute("data-regselect-elsewhere", "");
        form.appendChild(field);
      }
    });
    regselectSync(root);
  }

  function bindRegselect(scope) {
    var root = scope.querySelector ? scope.querySelector("[data-regselect]") : null;
    root = root || regselectRoot(scope);
    if (root) {
      regselectRestore(root);
    }
  }

  /* Only the register's own pages carry a selection on: opened from anywhere
     else, the list starts with nothing ticked. */
  if (document.querySelector("[data-regselect]")) {
    var entry = window.performance.getEntriesByType
      ? window.performance.getEntriesByType("navigation")[0]
      : null;
    var cameFrom = document.referrer.split(/[?#]/)[0];
    if (
      cameFrom !== window.location.origin + window.location.pathname &&
      !(entry && (entry.type === "reload" || entry.type === "back_forward"))
    ) {
      regselectStore(null);
    }
    bindRegselect(document);
  }

  /* A hand-over or «Saada vastutajale» ends the selection; the download keeps it. */
  document.addEventListener("submit", function (event) {
    if (event.target && event.target.id === "regselect" && !event.defaultPrevented) {
      var button = event.submitter;
      if (button && button.hasAttribute("formaction")) {
        regselectStore(null);
      }
    }
  });

  function regselectSync(root) {
    var rows = root.querySelectorAll("input[data-regselect-row]");
    var ticked = root.querySelectorAll("input[data-regselect-row]:checked").length;
    var flag = root.querySelector("[data-regselect-all-flag]");
    var all = flag && flag.value === "1";
    var picked = ticked + regselectElsewhere(root).length;
    var count = all ? Number(root.getAttribute("data-total")) || picked : picked;
    var bar = root.querySelector("[data-regselect-bar]");
    var kellele = root.querySelector("#regselect-kellele");
    var opener = root.querySelector("[data-regselect-handover]");
    root.classList.toggle("is-selecting", count > 0);
    if (bar) {
      bar.hidden = count === 0;
    }
    if (count === 0 && kellele) {
      kellele.hidden = true;
      if (opener) {
        opener.setAttribute("aria-expanded", "false");
      }
    }
    root.querySelectorAll("[data-regselect-count]").forEach(function (label) {
      label.textContent = String(count);
    });
    root.querySelectorAll("[data-regselect-noun]").forEach(function (label) {
      label.textContent = count === 1 ? "teema" : "teemat";
    });
    var page = root.querySelector("input[data-regselect-page]");
    if (page) {
      page.checked = rows.length > 0 && ticked === rows.length;
      page.indeterminate = ticked > 0 && ticked < rows.length;
    }
    var more = root.querySelector("[data-regselect-all]");
    if (more) {
      more.hidden = all || rows.length === 0 || ticked !== rows.length;
    }
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    var root = regselectRoot(box);
    if (!root) {
      return;
    }
    var flag = root.querySelector("[data-regselect-all-flag]");
    if (box.hasAttribute("data-regselect-page")) {
      root.querySelectorAll("input[data-regselect-row]").forEach(function (row) {
        row.checked = box.checked;
      });
      if (!box.checked && flag) {
        flag.value = "";
      }
    } else if (box.hasAttribute("data-regselect-row")) {
      if (!box.checked && flag) {
        flag.value = "";
      }
    } else {
      return;
    }
    regselectRemember(root);
    regselectSync(root);
  });

  document.addEventListener("click", function (event) {
    var target = event.target && event.target.closest ? event.target : null;
    var root = regselectRoot(target);
    if (!root) {
      return;
    }
    var flag = root.querySelector("[data-regselect-all-flag]");
    var kellele = root.querySelector("#regselect-kellele");
    var opener = root.querySelector("[data-regselect-handover]");
    if (target.closest("[data-regselect-all]")) {
      if (flag) {
        flag.value = "1";
      }
      regselectRemember(root);
      regselectSync(root);
    } else if (target.closest("[data-regselect-clear]")) {
      root.querySelectorAll("input[data-regselect-row]").forEach(function (row) {
        row.checked = false;
      });
      if (flag) {
        flag.value = "";
      }
      regselectForget(root);
      regselectRemember(root);
      regselectSync(root);
    } else if (target.closest("[data-regselect-handover]") && kellele) {
      kellele.hidden = !kellele.hidden;
      opener.setAttribute("aria-expanded", kellele.hidden ? "false" : "true");
      if (!kellele.hidden) {
        var select = kellele.querySelector("select");
        if (select) {
          select.focus();
        }
      }
    } else if (target.closest("[data-regselect-handover-cancel]") && kellele) {
      kellele.hidden = true;
      if (opener) {
        opener.setAttribute("aria-expanded", "false");
        opener.focus();
      }
    }
  });

  /* ---- Search filters apply as they change ------------------------------
   * templates/search/results.html: the «Ainult minu teemad» box submits the
   * filter form at once, and the selects carry `data-autosubmit` (app.js), which
   * waits for a choice made with the arrow keys; «Näita» stays for anyone
   * without this. */
  document.addEventListener("change", function (event) {
    var form = event.target && event.target.closest ? event.target.closest("[data-search-filters]") : null;
    if (form && event.target.type === "checkbox") {
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit();
      } else {
        form.submit();
      }
    }
  });

  /* ---- A tooltip that does not wait -------------------------------------
   * The browser's own `title` shows after about a second, which on a small dot
   * reads as «this does nothing». An element with `data-instant-tip="text"`
   * shows that text at once, on pointer hover and on keyboard focus, in one
   * element appended to <body> so no scroll box or overflow clips it. Escape,
   * leaving the element, scrolling and an HTMX swap put it away. Nothing else
   * depends on it: the element carries its own accessible name.
   *
   * Delegated on `document`, so elements arriving by an HTMX swap work without
   * a re-bind. */
  var instantTip = null;
  var instantTipOwner = null;

  function hideInstantTip() {
    if (instantTip && instantTip.parentNode) {
      instantTip.parentNode.removeChild(instantTip);
    }
    instantTip = null;
    instantTipOwner = null;
  }

  function showInstantTip(owner, fullText) {
    var text = fullText || owner.getAttribute("data-instant-tip");
    if (!text) {
      return;
    }
    if (instantTipOwner === owner && instantTip) {
      return;
    }
    hideInstantTip();
    var tip = document.createElement("div");
    tip.className = "instanttip";
    tip.setAttribute("role", "tooltip");
    tip.textContent = text;
    document.body.appendChild(tip);
    var box = owner.getBoundingClientRect();
    var width = tip.offsetWidth;
    var height = tip.offsetHeight;
    var left = box.left + box.width / 2 - width / 2;
    left = Math.max(8, Math.min(left, document.documentElement.clientWidth - width - 8));
    /* Above the element, or below it when there is no room above. */
    var top = box.top - height - 8;
    if (top < 8) {
      top = box.bottom + 8;
    }
    tip.style.left = left + "px";
    tip.style.top = top + "px";
    instantTip = tip;
    instantTipOwner = owner;
  }

  function instantTipOwnerOf(target) {
    return target && target.closest ? target.closest("[data-instant-tip]") : null;
  }

  /* ---- A shortened text shows in full on hover ----------------------------
   * Row texts across the app are cut to one line with «…» (or to a few lines
   * with a line clamp) so a list stays scannable: the step on Minu asjad, the
   * Teema title on Osakond, «Järgmiseks» on Teemad. The owner, 2026-12-14:
   * pointing at a cut text should show all of it. The same tip as above, with
   * the element's own text, and **only when the text really is cut** — a text
   * that fits needs no second copy of itself. Decided by the CSS that cuts it
   * (`text-overflow: ellipsis` or a line clamp), so a new list gets this
   * without a template change. An element with its own `title` keeps it.
   *
   * Pointer only. The cut is visual: a screen reader reads the whole text
   * already, and a keyboard row opens to the Teema, where the text is whole. */
  var CLIP_SEARCH_DEPTH = 3;

  function isClipped(element) {
    var style = window.getComputedStyle(element);
    var clamp = style.webkitLineClamp || style.getPropertyValue("-webkit-line-clamp");
    if (clamp && clamp !== "none") {
      return element.scrollHeight > element.clientHeight + 1;
    }
    if (style.textOverflow === "ellipsis") {
      return element.scrollWidth > element.clientWidth + 1;
    }
    return false;
  }

  function clippedTextOf(target) {
    var element = target && target.nodeType === 1 ? target : null;
    for (var depth = 0; element && depth < CLIP_SEARCH_DEPTH; depth += 1) {
      if (element === document.body) {
        return null;
      }
      if (element.hasAttribute("title")) {
        return null;
      }
      if (isClipped(element)) {
        var text = (element.textContent || "").replace(/\s+/g, " ").trim();
        return text ? { owner: element, text: text } : null;
      }
      element = element.parentElement;
    }
    return null;
  }

  document.addEventListener("mouseover", function (event) {
    var owner = instantTipOwnerOf(event.target);
    if (owner) {
      showInstantTip(owner);
      return;
    }
    var clipped = clippedTextOf(event.target);
    if (clipped) {
      showInstantTip(clipped.owner, clipped.text);
    }
  });
  document.addEventListener("mouseout", function (event) {
    if (instantTipOwner && !instantTipOwner.contains(event.relatedTarget)) {
      hideInstantTip();
    }
  });
  document.addEventListener("focusin", function (event) {
    var owner = instantTipOwnerOf(event.target);
    if (owner) {
      showInstantTip(owner);
    }
  });
  document.addEventListener("focusout", function (event) {
    if (instantTipOwnerOf(event.target)) {
      hideInstantTip();
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      hideInstantTip();
    }
  });
  window.addEventListener("scroll", hideInstantTip, true);

  /* «Kõik» in a group of ticks is the group with nothing ticked: it clears the
     others, and it is on exactly while none of them is. */
  function syncChoiceAll(group) {
    var all = group.querySelector("[data-choice-all]");
    if (all) {
      all.checked = !group.querySelector("input[name]:checked");
    }
  }
  document.addEventListener("change", function (event) {
    var group = event.target.closest && event.target.closest(".choicegroup");
    if (!group) {
      return;
    }
    if (event.target.matches("[data-choice-all]")) {
      group.querySelectorAll("input[name]:checked").forEach(function (box) {
        box.checked = false;
      });
    }
    syncChoiceAll(group);
  });
  /* A page the browser brings back restores its ticks, this one included. */
  window.addEventListener("pageshow", function () {
    document.querySelectorAll(".choicegroup").forEach(syncChoiceAll);
  });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    hideInstantTip();
    bindAll(event.target);
    bindRegselect(event.target);
    focusFirstRefusal(event.target);
  });
})();
