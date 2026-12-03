// Help while filling in forms (base.html):
// - a sum field (apps.ui.forms.SumField, marked data-sum) groups digits as you
//   type: 690000 → «690 000», so a missing or extra zero is easy to see;
// - a form marked data-warn-unsaved (templates/ui/form.html) asks before the
//   page is left with changes that were not saved;
// - «/» outside a field puts the cursor in the list's search (templates/ui/list.html);
// - a select marked data-autosubmit sends its form on change (the language).
(function () {
  "use strict";

  function groupDigits(digits) {
    return digits.replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  }

  function formatSum(input) {
    const before = input.value;
    const caret = input.selectionStart ?? before.length;
    const digitsBeforeCaret = before.slice(0, caret).replace(/\D/g, "").length;
    const digits = before.replace(/\D/g, "").replace(/^0+(?=\d)/, "");
    const after = groupDigits(digits);
    if (after === before) return;
    input.value = after;
    // Put the caret back after the same number of digits.
    let seen = 0;
    let position = 0;
    while (position < after.length && seen < digitsBeforeCaret) {
      if (/\d/.test(after[position])) seen += 1;
      position += 1;
    }
    if (document.activeElement === input) input.setSelectionRange(position, position);
  }

  document.addEventListener("input", function (event) {
    const input = event.target;
    if (input instanceof HTMLInputElement && input.hasAttribute("data-sum")) formatSum(input);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    if (target.closest && target.closest("input, textarea, select, [contenteditable], dialog[open]")) return;
    const search = document.getElementById("list-search");
    if (!search || search.offsetParent === null) return;
    event.preventDefault();
    search.focus();
    search.select();
  });

  document.addEventListener("change", function (event) {
    const field = event.target;
    if (field.matches && field.matches("select[data-autosubmit]") && field.form) {
      field.form.requestSubmit();
    }
  });

  // --- unsaved changes ------------------------------------------------------
  const dirty = new Set();

  document.addEventListener("input", markDirty);
  document.addEventListener("change", markDirty);
  function markDirty(event) {
    const form = event.target.closest && event.target.closest("form[data-warn-unsaved]");
    if (!form) return;
    dirty.add(form);
    form.dataset.dirty = ""; // read by modal.js before an accidental close
  }

  document.addEventListener("submit", function (event) {
    dirty.delete(event.target);
    if (event.target.dataset) delete event.target.dataset.dirty;
  });

  // A form swapped out by htmx (the modal closed, a region refreshed) is gone.
  document.addEventListener("htmx:afterSwap", function () {
    dirty.forEach(function (form) {
      if (!form.isConnected) dirty.delete(form);
    });
  });

  window.addEventListener("beforeunload", function (event) {
    const unsaved = Array.from(dirty).some(function (form) {
      return form.isConnected && !form.closest("dialog:not([open])");
    });
    if (!unsaved) return;
    event.preventDefault();
    event.returnValue = ""; // older browsers need it to show the question
  });
})();
