/* «Küsi andmetelt»: the seconds on the waiting card, and one press for one question.
 *
 * The answer is made on the server while the page stands (docs/adr/0260, amendment
 * 27.12.2026): the card (templates/stats_chat/_turn.html) asks for it by itself, with
 * htmx. This script counts the seconds on that card from the moment the question was
 * sent, and turns the button into a disabled «Küsin…» so the question is not sent twice.
 * When the browser restores the page from its back/forward cache, the button is put back. */
(function () {
  "use strict";

  var opened = Date.now();

  function count() {
    document.querySelectorAll("[data-kusi-elapsed]").forEach(function (mark) {
      var before = Number(mark.getAttribute("data-kusi-elapsed")) || 0;
      mark.textContent = before + Math.floor((Date.now() - opened) / 1000) + " s";
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("[data-kusi-form]")) return;
    if (event.defaultPrevented) return;
    var button = form.querySelector("[data-kusi-submit]");
    if (!button) return;
    button.setAttribute("data-kusi-label", button.textContent);
    // Disabled after the browser has taken the submission, so it still posts.
    window.setTimeout(function () {
      button.disabled = true;
      button.textContent = "Küsin…";
    }, 0);
  });

  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) return;
    var button = document.querySelector("[data-kusi-submit][data-kusi-label]");
    if (!button) return;
    button.disabled = false;
    button.textContent = button.getAttribute("data-kusi-label");
  });

  if (document.querySelector("[data-kusi-elapsed]")) {
    count();
    window.setInterval(count, 1000);
  }
})();
