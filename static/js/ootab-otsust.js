/* Haldus → Ootab otsust (docs/adr/0283): ticking rows and the bar that confirms them.
 *
 * A group's box ticks every row in it that may be ticked. The bar says how many are ticked
 * and what they would be answered; the server checks each row again. After a row was swapped
 * the focus moves to it, so a keyboard does not start again from the top of the page.
 */
(function () {
  "use strict";

  function bar() {
    return document.getElementById("dec-bar");
  }

  function picks(scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll("[data-dec-pick]"));
  }

  function draw() {
    var place = bar();
    if (!place) return;
    var on = picks().filter(function (box) {
      return box.checked;
    });
    var said = [];
    var counts = {};
    on.forEach(function (box) {
      var answer = box.dataset.decPick;
      if (!counts[answer]) said.push(answer);
      counts[answer] = (counts[answer] || 0) + 1;
    });
    picks().forEach(function (box) {
      box.closest(".dec__row").classList.toggle("is-picked", box.checked);
    });
    document.querySelectorAll("[data-dec-group]").forEach(function (box) {
      var rows = picks(box.closest(".dec__group"));
      var ticked = rows.filter(function (row) {
        return row.checked;
      }).length;
      box.checked = rows.length > 0 && ticked === rows.length;
      box.indeterminate = ticked > 0 && ticked < rows.length;
      box.disabled = rows.length === 0;
    });
    place.querySelector("[data-dec-number]").textContent = String(on.length);
    place.querySelector("[data-dec-answers]").textContent = said
      .map(function (answer) {
        return counts[answer] + " " + answer;
      })
      .join(", ");
    place.hidden = on.length === 0;
  }

  /* The rows of the page as they came. One that was answered since is no longer in the list, so
   * what waits has moved up by it: the links to the other pages say by how many (`nihe`), and
   * none is passed over. */
  var came = Array.prototype.map.call(document.querySelectorAll("[data-dec-state]"), function (row) {
    return { id: row.id, state: row.dataset.decState };
  });
  var before = Number(new URLSearchParams(window.location.search).get("nihe")) || 0;

  function page() {
    var left = came.filter(function (row) {
      var now = document.getElementById(row.id);
      return !now || now.dataset.decState !== row.state;
    }).length;
    document.querySelectorAll(".pagination a[href]").forEach(function (link) {
      var to = new URL(link.href);
      if (before + left) to.searchParams.set("nihe", String(before + left));
      else to.searchParams.delete("nihe");
      link.href = to.search;
    });
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches) return;
    if (box.matches("[data-dec-group]")) {
      picks(box.closest(".dec__group")).forEach(function (row) {
        row.checked = box.checked;
      });
      draw();
    } else if (box.matches("[data-dec-pick]")) {
      draw();
    }
  });

  document.addEventListener("click", function (event) {
    if (!event.target.closest || !event.target.closest("[data-dec-clear]")) return;
    picks().forEach(function (box) {
      box.checked = false;
    });
    draw();
  });

  document.body.addEventListener("htmx:afterSettle", function (event) {
    draw();
    page();
    var row = event.target;
    if (!row.matches || !row.matches(".dec__row") || row.contains(document.activeElement)) return;
    // An open «Muuda» first: one selector for both would find «Jah», which stands before it.
    var next =
      row.querySelector(".dec__edit textarea, .dec__edit select, .dec__edit input[type=text]") ||
      row.querySelector("button");
    if (next && document.activeElement === document.body) next.focus({ preventScroll: true });
  });

  draw();
})();
