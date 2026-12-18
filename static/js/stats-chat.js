/* «Küsi andmetelt»: show that the answer is being made (owner, 18.12.2026).
 *
 * The question is an ordinary form post that takes up to a minute and a half,
 * and until now the only sign of life was the browser tab's spinner. On submit
 * this script shows the waiting card (templates/stats_chat/ask.html) above the
 * form with the question as typed, a moving mark and the seconds counting, and
 * turns the button into a disabled «Küsin…» so the question is not sent twice.
 * The post itself is unchanged: without script it still works, just silently.
 * When the browser restores the page from its back/forward cache, or the page
 * is still here well after the longest answer could take (the post failed
 * without leaving the page), the form is put back as it was. */
(function () {
  "use strict";

  var timer = null;
  var giveUp = null;
  // Longer than the slowest answer (about 90 s) plus the server's own margin.
  var GIVE_UP_MS = 150000;

  function reset(form) {
    var card = document.querySelector("[data-kusi-waiting]");
    var button = form.querySelector("[data-kusi-submit]");
    if (timer) {
      window.clearInterval(timer);
      timer = null;
    }
    if (giveUp) {
      window.clearTimeout(giveUp);
      giveUp = null;
    }
    if (card) card.hidden = true;
    form.hidden = false;
    if (button) {
      button.disabled = false;
      button.textContent = button.getAttribute("data-kusi-label") || button.textContent;
    }
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("[data-kusi-form]")) return;
    if (event.defaultPrevented) return;
    var field = form.querySelector("textarea[name]");
    var text = field ? field.value.trim() : "";
    if (!text) return;
    var card = document.querySelector("[data-kusi-waiting]");
    var button = form.querySelector("[data-kusi-submit]");
    if (button) {
      if (!button.getAttribute("data-kusi-label")) {
        button.setAttribute("data-kusi-label", button.textContent);
      }
      // Disabled after the browser has taken the submission, so it still posts.
      window.setTimeout(function () {
        button.disabled = true;
        button.textContent = "Küsin…";
      }, 0);
    }
    if (!card) return;
    var echo = card.querySelector("[data-kusi-echo]");
    var elapsed = card.querySelector("[data-kusi-elapsed]");
    if (echo) echo.textContent = text;
    card.hidden = false;
    form.hidden = true;
    var started = Date.now();
    if (elapsed) {
      elapsed.textContent = "0 s";
      timer = window.setInterval(function () {
        elapsed.textContent = Math.floor((Date.now() - started) / 1000) + " s";
      }, 1000);
    }
    giveUp = window.setTimeout(function () {
      reset(form);
    }, GIVE_UP_MS);
    card.scrollIntoView({ block: "center", behavior: "smooth" });
  });

  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) return;
    var form = document.querySelector("[data-kusi-form]");
    if (form) reset(form);
  });
})();
