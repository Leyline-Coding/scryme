// Profile deck import (#299): import the ticked decks one at a time, showing how far along it is.
//
// The form would otherwise post every deck in one request that says nothing until it finishes,
// which invites a second click. The server refuses to import the same deck twice either way;
// this is what makes the wait visible. Without this script the form still posts normally.
(function () {
  "use strict";

  var form = document.getElementById("profile-import");
  if (!form || !window.fetch || !window.FormData) return;

  var running = false;
  var button = form.querySelector("button[type=submit]");
  var progress = form.querySelector("[data-progress]");
  var bar = form.querySelector("progress");
  var text = form.querySelector("[data-progress-text]");
  var summary = form.querySelector("[data-summary]");
  var doneLink = form.querySelector("[data-done-link]");

  function importOne(url, ownership) {
    var body = new FormData();
    body.append("url", url);
    body.append("ownership", ownership);
    return fetch(form.dataset.oneUrl, { method: "POST", body: body, credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) return { status: "failed", detail: "The server answered " + resp.status + "." };
        return resp.json();
      })
      .catch(function () {
        return { status: "failed", detail: "The request did not get through." };
      });
  }

  var LABELS = { imported: "imported", exists: "already imported", failed: "failed" };

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (running) return;

    var boxes = Array.prototype.slice.call(form.querySelectorAll("input[name=urls]:checked"));
    if (!boxes.length) {
      summary.textContent = "Tick at least one deck to import.";
      summary.classList.remove("hidden");
      return;
    }

    running = true;
    var ownership = form.querySelector("input[name=ownership]").value;
    var counts = { imported: 0, exists: 0, failed: 0 };

    // Lock the page down for the duration: nothing here should start a second import.
    button.disabled = true;
    button.textContent = "Importing…";
    Array.prototype.forEach.call(form.querySelectorAll("input[name=urls], button[type=button]"),
      function (el) { el.disabled = true; });
    summary.classList.add("hidden");
    progress.classList.remove("hidden");
    bar.max = boxes.length;
    bar.value = 0;

    function step(index) {
      if (index >= boxes.length) return finish();
      var row = boxes[index].closest("li");
      var name = row.querySelector("[data-deck-name]").textContent;
      var status = row.querySelector("[data-deck-status]");
      text.textContent = "Importing " + (index + 1) + " of " + boxes.length + ": " + name;
      status.textContent = "importing…";
      return importOne(boxes[index].value, ownership).then(function (result) {
        var key = LABELS[result.status] ? result.status : "failed";
        counts[key] += 1;
        status.textContent = LABELS[key] + (key === "failed" && result.detail ? " — " + result.detail : "");
        bar.value = index + 1;
        return step(index + 1);
      });
    }

    function finish() {
      var parts = [counts.imported + " imported"];
      if (counts.exists) parts.push(counts.exists + " already imported");
      if (counts.failed) parts.push(counts.failed + " failed");
      text.textContent = "Done: " + parts.join(", ") + ".";
      button.textContent = "Import finished";
      if (!counts.failed) {
        window.location.assign(form.dataset.doneUrl);
        return;
      }
      // Something failed: stay here so the reasons beside each deck can be read.
      summary.textContent = "Some decks could not be imported. The reason is shown beside each one.";
      summary.classList.remove("hidden");
      doneLink.classList.remove("hidden");
      doneLink.classList.add("inline-block");
    }

    step(0);
  });
})();
