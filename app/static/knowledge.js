// A lexicon entry (REQ-016): every field saves itself when it is left; the page shows the new text when the
// editor is closed again.
(function () {
  "use strict";
  var box = document.querySelector("[data-knowledge]");
  if (!box) { return; }
  var state = box.querySelector("[data-save-state]");
  var changed = false;
  box.addEventListener("change", function (event) {
    var field = event.target.getAttribute("data-field");
    if (!field) { return; }
    var data = new FormData();
    data.set("csrf", box.getAttribute("data-csrf"));
    data.set("field", field);
    data.set("value", event.target.value);
    fetch("/knowledge/" + box.getAttribute("data-entry") + "/field",
          { method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (response) {
        return response.json().catch(function () { return {}; })
          .then(function (result) { return { ok: response.ok, result: result }; });
      })
      .then(function (answer) {
        if (answer.ok) {
          changed = true;
          state.textContent = box.getAttribute("data-saved");
          state.classList.remove("failed");
          return;
        }
        // The server says why, for example that another entry already has the name (criterion 13).
        state.textContent = answer.result.error || box.getAttribute("data-failed");
        state.classList.add("failed");
      })
      .catch(function () {
        state.textContent = box.getAttribute("data-failed");
        state.classList.add("failed");
      });
  });
  box.addEventListener("toggle", function () {
    if (!box.open && changed) { window.location.reload(); }
  });
})();
