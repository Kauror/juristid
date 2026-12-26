/* «Praegu avatud ka: Marko» (docs/adr/0266): who else has this Teema open.
 *
 * The Teema page and «Muuda teemat» carry an empty `[data-also-open]` line with
 * the address to tell. The page says it is open when it loads and every 30
 * seconds after that, prints the sentence it gets back, and says so when it is
 * left. An answer that is not the sentence (signed out, no longer allowed)
 * stops it: the page never retries by itself.
 */
(function () {
  "use strict";

  var EVERY = 30000;
  var timer = null;
  var line = "";
  /* Which open page this is: two tabs, or the page left and the one opened
   * after it, are one person, who has left when the last of them has. */
  var page = "";

  function slot() {
    return document.querySelector("[data-also-open]");
  }

  function show() {
    var place = slot();
    if (place && place.textContent !== line) place.textContent = line;
  }

  function body(leaving) {
    var data = new URLSearchParams();
    var field = document.querySelector('input[name="csrfmiddlewaretoken"]');
    data.append("csrfmiddlewaretoken", field ? field.value : "");
    data.append("leht", page);
    if (leaving) data.append("lahkun", "1");
    return data;
  }

  function stop() {
    if (timer) window.clearInterval(timer);
    timer = null;
    line = "";
    show();
  }

  function tell() {
    var place = slot();
    if (!place) return;
    fetch(place.getAttribute("data-also-open"), {
      method: "POST",
      body: body(false),
      credentials: "same-origin",
      /* Signed out answers with a redirect. "manual" lets it arrive as an answer
       * that is not ok, which stops the asking; "error" made it look like a lost
       * connection, which does not. */
      redirect: "manual",
      headers: { Accept: "application/json" },
    })
      .then(function (answer) {
        if (!answer.ok) {
          stop();
          return null;
        }
        return answer.json();
      })
      .then(function (said) {
        if (!said || !timer) return;
        line = said.line;
        show();
      })
      .catch(function () {
        /* No connection for a moment: whoever was named may have left. */
        line = "";
        show();
      });
  }

  function start() {
    if (timer || !slot()) return;
    page = Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
    timer = window.setInterval(tell, EVERY);
    tell();
  }

  function leave() {
    var place = slot();
    if (!timer || !place) return;
    stop();
    navigator.sendBeacon(place.getAttribute("data-also-open"), body(true));
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
  window.addEventListener("pagehide", leave);
  /* Back to a page the browser kept: it is open again. */
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) start();
  });
  /* A save may redraw the heading; the sentence goes back into it. */
  document.addEventListener("htmx:afterSettle", show);
})();
