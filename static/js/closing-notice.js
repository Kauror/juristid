/* «Eelnõude töölaud sulgub uuendamiseks kell 14.20. Salvesta oma töö.» (docs/adr/0275).
 *
 * Every open page asks once a minute whether the site closes soon, and shows the
 * line it gets back. The last answer is kept for the tab, so moving between pages
 * neither asks again within the minute nor makes the line blink.
 */
(function () {
  "use strict";

  var EVERY = 60000;
  var KEY = "closing-notice";

  function place() {
    return document.querySelector("[data-closing-notice]");
  }

  function show(line) {
    var box = place();
    var text = box.querySelector("p");
    if (text.textContent !== line) text.textContent = line;
    box.hidden = !line;
  }

  function kept() {
    try {
      return JSON.parse(window.sessionStorage.getItem(KEY)) || {};
    } catch (error) {
      return {};
    }
  }

  function keep(line) {
    try {
      window.sessionStorage.setItem(KEY, JSON.stringify({ at: Date.now(), line: line }));
    } catch (error) {
      /* No storage: the next page asks for itself. */
    }
  }

  function ask() {
    fetch(place().getAttribute("data-closing-notice"), {
      credentials: "same-origin",
      redirect: "error",
      headers: { Accept: "application/json" },
    })
      .then(function (answer) {
        return answer.ok ? answer.json() : null;
      })
      .then(function (said) {
        if (!said) return;
        keep(said.line);
        show(said.line);
      })
      .catch(function () {
        /* Closed already, or no connection: what stands on the page stays. */
      });
  }

  function start() {
    if (!place()) return;
    var last = kept();
    var age = Date.now() - last.at;
    if (age >= 0 && age < EVERY) {
      show(last.line);
      window.setTimeout(function () {
        ask();
        window.setInterval(ask, EVERY);
      }, EVERY - age);
      return;
    }
    ask();
    window.setInterval(ask, EVERY);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
