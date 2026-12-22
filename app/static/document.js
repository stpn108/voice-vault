// A documentation (REQ-017): fields save themselves when they are left, copying as Markdown, and the mind map,
// drawn from the chapters the server wrote into the page.
(function () {
  "use strict";
  document.querySelectorAll("[data-autosave]").forEach(function (box) {
    var state = box.querySelector("[data-save-state]");
    var changed = false;
    function failed(text) {
      state.textContent = text || box.getAttribute("data-failed");
      state.classList.add("failed");
    }
    box.addEventListener("change", function (event) {
      var field = event.target.getAttribute("data-field");
      if (!field) { return; }
      var data = new FormData();
      data.set("csrf", box.getAttribute("data-csrf"));
      data.set("field", field);
      data.set("value", event.target.value);
      fetch(box.getAttribute("data-autosave"),
            { method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (response) {
          return response.json().catch(function () { return {}; })
            .then(function (result) {
              if (!response.ok) { failed(result.error); return; }
              changed = true;
              state.textContent = box.getAttribute("data-saved");
              state.classList.remove("failed");
            });
        })
        .catch(function () { failed(); });
    });
    box.addEventListener("toggle", function () {
      if (!box.open && changed) { window.location.reload(); }
    });
  });

  var payload = JSON.parse(document.getElementById("document-data").textContent);

  // Copy as Markdown, with the open questions only if ticked. Without a clipboard the text is shown and selected.
  var copy = document.querySelector("[data-copy-document]");
  var label = copy.textContent;
  copy.hidden = false;
  copy.addEventListener("click", function () {
    var text = copy.form.elements.questions.checked ? payload.questions : payload.plain;
    function show() {
      var box = document.querySelector("[data-copy-fallback]");
      box.hidden = false;
      var area = box.querySelector("textarea");
      area.value = text;
      area.focus();
      area.select();
    }
    if (!navigator.clipboard || !window.isSecureContext) { show(); return; }
    navigator.clipboard.writeText(text).then(function () {
      copy.textContent = copy.getAttribute("data-done");
      window.setTimeout(function () { copy.textContent = label; }, 2000);
    }, show);
  });

  // The mind map: the document in the middle, subject areas to its right and left, sub-chapters outside.
  var holder = document.getElementById("graph");
  if (!holder || !window.cytoscape) { return; }
  var css = getComputedStyle(document.documentElement);
  function v(name) { return css.getPropertyValue(name).trim(); }
  var WIDTH = [220, 190, 200], COLUMN = 290, CHARS = 25, LINE = 18, GAP = 22;
  function lines(text) { return Math.max(1, Math.ceil(text.length / CHARS)); }
  function height(node) { return lines(node.label) * LINE + 20; }
  function block(area) {
    var inner = area.children.reduce(function (sum, sub) { return sum + height(sub) + GAP; }, 0);
    return Math.max(height(area) + GAP, inner);
  }
  var elements = [];
  function add(node, level, x, y, parent) {
    elements.push({ data: { id: node.id, label: node.label, anchor: node.anchor || "", level: level, w: WIDTH[level],
                            h: height(node) - 20 }, position: { x: x, y: y } });
    if (parent) { elements.push({ data: { id: parent + "-" + node.id, source: parent, target: node.id } }); }
  }
  var root = payload.map;
  add(root, 0, 0, 0, null);
  // The first areas go to the right until half of the height is used, the rest to the left.
  var total = root.children.reduce(function (sum, area) { return sum + block(area); }, 0);
  var sides = [[], []], used = 0;
  root.children.forEach(function (area) {
    sides[used === 0 || used + block(area) / 2 <= total / 2 ? 0 : 1].push(area);
    used += block(area);
  });
  sides.forEach(function (areas, side) {
    var direction = side === 0 ? 1 : -1;
    var top = -areas.reduce(function (sum, area) { return sum + block(area); }, 0) / 2;
    areas.forEach(function (area) {
      add(area, 1, direction * COLUMN, top + block(area) / 2, root.id);
      var inner = area.children.reduce(function (sum, sub) { return sum + height(sub) + GAP; }, 0);
      var y = top + (block(area) - inner) / 2;
      area.children.forEach(function (sub) {
        add(sub, 2, direction * 2 * COLUMN, y + (height(sub) + GAP) / 2, area.id);
        y += height(sub) + GAP;
      });
      top += block(area);
    });
  });
  var cy = window.cytoscape({
    container: holder, elements: elements, layout: { name: "preset" }, minZoom: 0.2, maxZoom: 3,
    autoungrabify: true, userZoomingEnabled: false,
    style: [
      { selector: "node", style: { "label": "data(label)", "text-wrap": "wrap", "text-max-width": "data(w)",
        "font-size": "13px", "font-family": getComputedStyle(document.body).fontFamily, "font-weight": 500,
        "color": v("--text"), "text-valign": "center", "text-halign": "center", "shape": "round-rectangle",
        "width": "data(w)", "height": "data(h)", "padding": "10px", "background-color": v("--surface"),
        "border-width": 1.2, "border-color": v("--faint") } },
      { selector: "node[level = 1]", style: { "background-color": v("--accent-soft"), "border-color": v("--accent"),
        "font-weight": 700 } },
      { selector: "node[level = 0]", style: { "background-color": v("--accent"), "border-width": 0,
        "color": v("--surface"), "font-weight": 700, "font-size": "14px" } },
      { selector: "edge", style: { "width": 2, "line-color": v("--accent"), "opacity": 0.6, "curve-style": "taxi",
        "taxi-direction": "horizontal", "taxi-turn": "50%" } }
    ]
  });
  function fit() { cy.resize(); cy.fit(undefined, 24); if (cy.zoom() > 1.2) { cy.zoom(1.2); cy.center(); } }
  fit();
  document.querySelectorAll("[data-zoom]").forEach(function (button) {
    button.addEventListener("click", function () {
      var how = button.getAttribute("data-zoom");
      if (how === "fit") { fit(); return; }
      cy.zoom({ level: cy.zoom() * (how === "in" ? 1.3 : 1 / 1.3),
                renderedPosition: { x: holder.clientWidth / 2, y: holder.clientHeight / 2 } });
    });
  });
  var wrap = document.querySelector("[data-map-wrap]"), full = document.querySelector("[data-fullscreen]");
  function later() { window.setTimeout(fit, 60); }
  function size(max) { holder.style.height = max ? "100vh" : "min(60vh,34rem)"; full.setAttribute("aria-pressed", String(max)); later(); }
  function fallback() { size(wrap.classList.toggle("max")); }
  full.addEventListener("click", function () {
    if (document.fullscreenElement) { document.exitFullscreen(); return; }
    if (wrap.classList.contains("max") || !wrap.requestFullscreen) { fallback(); return; }
    wrap.requestFullscreen().catch(fallback);
  });
  document.addEventListener("fullscreenchange", function () { size(Boolean(document.fullscreenElement)); });
  cy.on("mouseover", "node[level > 0]", function () { holder.style.cursor = "pointer"; });
  cy.on("mouseout", "node", function () { holder.style.cursor = ""; });
  cy.on("tap", "node[level > 0]", function (event) {
    function go() { window.location.hash = event.target.data("anchor"); }
    if (wrap.classList.contains("max")) { fallback(); }
    if (document.fullscreenElement) { document.exitFullscreen().then(go, go); return; }
    go();
  });
})();
