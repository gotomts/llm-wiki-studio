// Artifact review: before a question is sent, ask the review frame what the Artifact
// shows right now and send that text with it. Without JavaScript the form posts as it is
// and Studio uses the stored HTML. With JavaScript, a question is never sent without the
// screen: if the frame does not answer in time, or answers with no text because the
// Artifact has not drawn yet, the owner sees why and keeps the input.
(function () {
  "use strict";
  var form = document.querySelector("form.question-form[data-review-nonce]");
  var frame = document.querySelector("iframe.artifact-frame[data-review-frame]");
  var problem = document.getElementById("ask-snapshot-problem");
  if (!form || !frame || !problem) return;
  var nonce = form.dataset.reviewNonce;
  var messageMax = Number(form.dataset.snapshotMax);
  var contextMax = Number(form.dataset.contextMax);
  var wait = Number(form.dataset.snapshotWait);
  var field = form.elements.namedItem("rendered");
  var pending = null;

  // Only this page's own frame, with this review's nonce, in exactly this shape.
  function snapshot(event) {
    if (event.source !== frame.contentWindow) return null;
    var data = event.data;
    if (!data || typeof data !== "object" || Array.isArray(data)) return null;
    if (Object.keys(data).sort().join(",") !== "nonce,text,type") return null;
    if (data.type !== "studio-review-snapshot" || data.nonce !== nonce) return null;
    if (typeof data.text !== "string" || data.text.length > messageMax) return null;
    return data.text;
  }

  function unavailable() {
    problem.textContent = problem.dataset.message;
    problem.hidden = false;
  }

  window.addEventListener("message", function (event) {
    var text = pending && snapshot(event);
    if (text === null || text === false) return;
    var done = pending;
    pending = null;
    done(text);
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (pending) return;
    problem.hidden = true;
    problem.textContent = "";
    var timer = setTimeout(function () {
      pending = null;
      unavailable();
    }, wait);
    pending = function (text) {
      clearTimeout(timer);
      var screen = text.split(/\s+/).filter(Boolean).join(" ").slice(0, contextMax);
      // An empty screen would fall back to the stored HTML, which misses whatever a
      // script draws: never send that silently.
      if (!screen) return unavailable();
      field.value = screen;
      form.submit();
    };
    frame.contentWindow.postMessage({ type: "studio-review-snapshot-request", nonce: nonce }, "*");
  });
})();
