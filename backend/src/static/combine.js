// Combine dialog (templates/_combine_modal.html): keep the finish columns in step with the
// printing chosen, so the form cannot ask for a finish that printing was never made in.
//
// The dialog arrives by HTMX, so everything here is delegated from the document. The server
// checks the same rules again; this only makes the dialog say so before it is submitted.
(function () {
  "use strict";

  var NAMES = { normal: "non-foil", foil: "foil", etched: "etched" };

  function form() { return document.getElementById("combine-form"); }

  function allowed(f) {
    var option = f.querySelector("select[name=target]").selectedOptions[0];
    var listed = option ? (option.dataset.finishes || "").split(" ").filter(Boolean) : [];
    // No finishes on record for this printing: allow them all rather than block the form.
    return listed.length ? listed : Object.keys(NAMES);
  }

  // Disable the columns the chosen printing lacks, moving any copies in them to one it has.
  function applyPrinting(f) {
    var ok = allowed(f);
    Array.prototype.forEach.call(f.querySelectorAll("[data-combine-row]"), function (row) {
      var inputs = Array.prototype.slice.call(row.querySelectorAll("input[data-finish]"));
      var home = inputs.filter(function (i) { return ok.indexOf(i.dataset.finish) >= 0; })[0];
      inputs.forEach(function (input) {
        var usable = ok.indexOf(input.dataset.finish) >= 0;
        if (!usable && home && Number(input.value) > 0) {
          home.value = Number(home.value || 0) + Number(input.value);
          input.value = 0;
        }
        input.disabled = !usable;
      });
    });

    var option = f.querySelector("select[name=target]").selectedOptions[0];
    var image = f.querySelector("[data-combine-image]");
    if (image && option && option.dataset.image) {
      image.src = option.dataset.image;
      image.classList.remove("hidden");
    } else if (image) {
      image.classList.add("hidden");
    }
    var missing = Object.keys(NAMES).filter(function (k) { return ok.indexOf(k) < 0; });
    f.querySelector("[data-combine-finish-note]").textContent = missing.length
      ? "This printing was not made in " + missing.map(function (k) { return NAMES[k]; }).join(" or ") + "."
      : "";
    summarise(f);
  }

  function summarise(f) {
    var total = 0, over = false;
    Array.prototype.forEach.call(f.querySelectorAll("[data-combine-row]"), function (row) {
      var sum = 0;
      Array.prototype.forEach.call(row.querySelectorAll("input[data-finish]:not(:disabled)"),
        function (i) { sum += Math.max(0, Math.floor(Number(i.value) || 0)); });
      var tooMany = sum > Number(row.dataset.max);
      row.querySelector("[data-combine-row-note]").classList.toggle("hidden", !tooMany);
      over = over || tooMany;
      total += sum;
    });
    f.querySelector("[data-combine-summary]").textContent =
      total + (total === 1 ? " copy" : " copies") + " will be filed under this printing.";
    f.querySelector("button[type=submit]").disabled = over || total === 0;
  }

  document.addEventListener("change", function (event) {
    var f = form();
    if (f && event.target.matches && event.target.matches("#combine-form select[name=target]")) applyPrinting(f);
  });
  document.addEventListener("input", function (event) {
    var f = form();
    if (f && event.target.matches && event.target.matches("#combine-form input[data-finish]")) summarise(f);
  });
  document.addEventListener("click", function (event) {
    var cancel = event.target.closest && event.target.closest("[data-combine-cancel]");
    if (cancel) cancel.closest("dialogue").remove();
  });
  document.body.addEventListener("htmx:afterSwap", function (event) {
    var f = form();
    if (f && event.target && event.target.id === "combine-modal") applyPrinting(f);
  });
})();
