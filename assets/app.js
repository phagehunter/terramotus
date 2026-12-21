// Terra Motus: search, hazard filter and sorting for the home page table.
// The table is complete without this script; it only narrows and reorders rows.
(function () {
  "use strict";
  var table = document.getElementById("table");
  if (!table) return;
  var tools = document.querySelector(".tools");
  var q = document.getElementById("q");
  var count = document.getElementById("count");
  var empty = document.getElementById("empty");
  var body = table.tBodies[0];
  var rows = Array.prototype.slice.call(body.rows);
  var kind = "all";
  tools.hidden = false;

  function apply() {
    var term = (q.value || "").trim().toLowerCase();
    var shown = 0;
    rows.forEach(function (r) {
      var ok = (kind === "all" || r.dataset.kind === kind) && (!term || r.dataset.q.indexOf(term) !== -1);
      r.hidden = !ok;
      if (ok) shown++;
    });
    empty.hidden = shown !== 0;
    count.textContent = shown === rows.length ? "" : shown + " of " + rows.length + " shown";
  }

  q.addEventListener("input", apply);
  tools.querySelectorAll(".seg button").forEach(function (b) {
    b.addEventListener("click", function () {
      kind = b.dataset.kind;
      tools.querySelectorAll(".seg button").forEach(function (o) { o.setAttribute("aria-pressed", String(o === b)); });
      apply();
    });
  });

  table.querySelectorAll("thead th[data-sort]").forEach(function (th) {
    var label = th.textContent;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    th.textContent = "";
    th.appendChild(btn);
    btn.addEventListener("click", function () {
      var key = th.dataset.sort;
      var dir = th.getAttribute("aria-sort") === "descending" ? "ascending" : "descending";
      table.querySelectorAll("thead th").forEach(function (o) { o.removeAttribute("aria-sort"); });
      th.setAttribute("aria-sort", dir);
      var sign = dir === "ascending" ? 1 : -1;
      rows.sort(function (a, b) {
        // Results of floods and hotspots are on different scales, so they sort within their own kind.
        if (key === "v" && a.dataset.kind !== b.dataset.kind) return a.dataset.kind < b.dataset.kind ? -1 : 1;
        var x = a.dataset[key], y = b.dataset[key];
        if (key === "v") { x = parseFloat(x); y = parseFloat(y); }
        return (x < y ? -1 : x > y ? 1 : 0) * sign;
      });
      rows.forEach(function (r) { body.appendChild(r); });
    });
  });
})();
