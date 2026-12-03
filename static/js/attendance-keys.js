// Marking the attendance sheet from the keyboard (templates/attendance/sheet_fragment.html).
// On a cell (its button focused, menu closed):
//   Б / 1 / P — present, Н / 2 / A — absent, О / 3 / E — excused,
//   Delete / Backspace / 0 — clear; the focus then moves to the next student;
//   arrows move between cells. Enter / Space still open the cell's menu.
// The mark is sent by the same menu item a click would use (one rule for both).
(function () {
  "use strict";

  const KEYS = {
    "б": "present", "1": "present", p: "present",
    "н": "absent", "2": "absent", a: "absent",
    "о": "excused", "3": "excused", e: "excused",
    Delete: "clear", Backspace: "clear", "0": "clear",
  };

  let focusAfterSwap = null;

  function triggerIn(cell) {
    return cell ? cell.querySelector(".mark-trigger") : null;
  }

  function neighbour(cell, rowStep, colStep) {
    const row = cell.parentElement;
    let targetRow = row;
    if (rowStep) {
      targetRow = rowStep > 0 ? row.nextElementSibling : row.previousElementSibling;
      while (targetRow && !triggerIn(targetRow.cells[cell.cellIndex])) {
        targetRow = rowStep > 0 ? targetRow.nextElementSibling : targetRow.previousElementSibling;
      }
      return targetRow ? targetRow.cells[cell.cellIndex] : null;
    }
    let index = cell.cellIndex + colStep;
    while (index > 0 && index < row.cells.length) {
      if (triggerIn(row.cells[index])) return row.cells[index];
      index += colStep;
    }
    return null;
  }

  document.addEventListener("keydown", function (event) {
    const trigger = event.target.closest && event.target.closest(".att-sheet .mark-trigger");
    if (!trigger || trigger.getAttribute("aria-expanded") === "true") return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const cell = trigger.closest("td");

    const moves = { ArrowDown: [1, 0], ArrowUp: [-1, 0], ArrowRight: [0, 1], ArrowLeft: [0, -1] };
    if (moves[event.key]) {
      const target = triggerIn(neighbour(cell, ...moves[event.key]));
      if (target) {
        event.preventDefault();
        target.focus();
      }
      return;
    }

    const status = KEYS[event.key] || KEYS[event.key.toLowerCase()];
    if (!status) return;
    const item = Array.from(cell.querySelectorAll("[hx-vals]")).find(function (button) {
      return button.getAttribute("hx-vals").includes('"status": "' + status + '"');
    });
    if (!item) return; // not allowed here (e.g. only «Clear» outside the student's dates)
    event.preventDefault();
    const below = neighbour(cell, 1, 0);
    focusAfterSwap = below ? below.id : cell.id;
    item.click();
  });

  // The cell comes back from the server; then the focus goes on down the column.
  document.addEventListener("htmx:afterSettle", function () {
    if (!focusAfterSwap) return;
    const id = focusAfterSwap;
    focusAfterSwap = null;
    window.setTimeout(function () {
      const target = triggerIn(document.getElementById(id));
      if (target) target.focus();
    }, 30);
  });

  // A month is wider than the screen: open it at today's lesson, not at the 1st.
  function showToday() {
    const today = document.querySelector(".att-sheet th.att-col-today");
    const frame = today && today.closest(".sheet-frame");
    if (!frame || frame.scrollWidth <= frame.clientWidth) return;
    const name = frame.querySelector(".att-sheet thead th");
    const left = today.offsetLeft - (name ? name.offsetWidth : 0) - 8;
    frame.scrollLeft = Math.max(0, left);
  }
  document.addEventListener("DOMContentLoaded", showToday);
})();
