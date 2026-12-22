// The print view of a documentation (REQ-017): the button opens the browser's print dialog.
(function () {
  "use strict";
  document.querySelector("[data-print]").addEventListener("click", function () { window.print(); });
})();
