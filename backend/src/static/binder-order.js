/* Drag-and-drop ordering for a binder's cards (#463).
 *
 * Each card tile in #binder-grid carries data-stack. Dragging a tile over another moves it
 * before or after that tile, depending on which half the pointer is in; the arrow buttons on a
 * tile make the same move one step at a time, for keyboards and touch screens. Every move posts
 * the whole order to the grid's data-reorder-url, and the page headings are renumbered. */
(function () {
  "use strict";
  var grid = document.getElementById("binder-grid");
  if (!grid || !grid.dataset.reorderUrl) return;
  var perPage = parseInt(grid.dataset.perPage || "0", 10) || 0;
  var status = document.getElementById("binder-order-status");
  var dragged = null;
  var orderAtStart = "";

  function tiles() {
    return Array.prototype.slice.call(grid.querySelectorAll("[data-stack]"));
  }

  function order() {
    return tiles().map(function (tile) { return tile.dataset.stack; }).join(",");
  }

  function say(text) {
    if (status) status.textContent = text;
  }

  /* Page headings sit between tiles, so they are rebuilt from the tiles' new order. */
  function paginate() {
    Array.prototype.forEach.call(grid.querySelectorAll("[data-page-label]"), function (label) {
      label.remove();
    });
    if (!perPage) return;
    tiles().forEach(function (tile, index) {
      if (index % perPage !== 0) return;
      var label = document.createElement("h2");
      label.setAttribute("data-page-label", "");
      label.className =
        "col-span-full mt-2 first:mt-0 text-xs font-semibold text-muted uppercase tracking-wide";
      label.textContent = "Page " + (index / perPage + 1);
      grid.insertBefore(label, tile);
    });
  }

  function save() {
    var body = new URLSearchParams();
    tiles().forEach(function (tile) { body.append("stack_id", tile.dataset.stack); });
    say("Saving…");
    fetch(grid.dataset.reorderUrl, { method: "POST", body: body, credentials: "same-origin" })
      .then(function (response) {
        say(response.ok ? "Order saved" : "Could not save the order — reload and try again");
      })
      .catch(function () {
        say("Could not save the order — check your connection");
      });
  }

  function finish() {
    paginate();
    if (order() !== orderAtStart) save();
  }

  grid.addEventListener("dragstart", function (event) {
    var tile = event.target.closest ? event.target.closest("[data-stack]") : null;
    if (!tile) return;
    dragged = tile;
    orderAtStart = order();
    tile.classList.add("opacity-40");
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", tile.dataset.stack);
  });

  grid.addEventListener("dragover", function (event) {
    if (!dragged) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    var over = event.target.closest ? event.target.closest("[data-stack]") : null;
    if (!over || over === dragged) return;
    var box = over.getBoundingClientRect();
    var after = event.clientX > box.left + box.width / 2;
    grid.insertBefore(dragged, after ? over.nextSibling : over);
  });

  grid.addEventListener("drop", function (event) {
    if (dragged) event.preventDefault();
  });

  grid.addEventListener("dragend", function () {
    if (!dragged) return;
    dragged.classList.remove("opacity-40");
    dragged = null;
    finish();
  });

  grid.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("[data-move]") : null;
    if (!button) return;
    event.preventDefault();
    var tile = button.closest("[data-stack]");
    var all = tiles();
    var from = all.indexOf(tile);
    var to = from + parseInt(button.dataset.move, 10);
    if (to < 0 || to >= all.length) return;
    orderAtStart = order();
    var target = all[to];
    grid.insertBefore(tile, to > from ? target.nextSibling : target);
    finish();
    button.focus();
  });
})();
