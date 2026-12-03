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

  const keyboardMarks = new WeakMap();
  const keyboardRequests = new WeakMap();

  function triggerIn(cell) {
    return cell ? cell.querySelector(".mark-trigger") : null;
  }

  function focusMark(trigger) {
    trigger.focus();
    const frame = trigger.closest(".sheet-frame");
    const header = frame?.querySelector(".att-sheet thead th");
    if (!header) return;
    const cell = trigger.getBoundingClientRect();
    const corner = header.getBoundingClientRect();
    if (cell.left < corner.right) frame.scrollLeft -= corner.right - cell.left;
    if (cell.top < corner.bottom) frame.scrollTop -= corner.bottom - cell.top;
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
        focusMark(target);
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
    keyboardMarks.set(item, { cellId: cell.id, nextId: below?.id });
    item.click();
    keyboardMarks.delete(item);
  });

  document.addEventListener("htmx:beforeRequest", function ({ detail }) {
    const mark = keyboardMarks.get(detail.elt);
    if (mark?.nextId) keyboardRequests.set(detail.xhr, mark);
  });

  // Only this mark's successful response can advance focus, after the cell's own refocus.
  document.addEventListener("htmx:afterSettle", function ({ detail }) {
    const mark = keyboardRequests.get(detail.xhr);
    if (!mark) return;
    keyboardRequests.delete(detail.xhr);
    if (!detail.successful) return;
    window.setTimeout(function () {
      const updatedCell = document.getElementById(mark.cellId);
      if (!updatedCell || updatedCell.querySelector('[role="alert"]')) return;
      if (!updatedCell.contains(document.activeElement)) return;
      const target = triggerIn(document.getElementById(mark.nextId));
      if (target) focusMark(target);
    }, 30);
  });

  // Scrolls to the lesson named in the address (#lesson-<pk>, from the home
  // page's «Not fully marked»), else to today's column.
  function showToday(frame) {
    if (!frame || frame.scrollWidth <= frame.clientWidth) return;
    const wanted = location.hash.startsWith("#lesson-")
      ? document.getElementById(location.hash.slice(1))
      : null;
    const today =
      (wanted && frame.contains(wanted) ? wanted : null) ||
      frame.querySelector(".att-sheet th.att-col-today");
    if (!today) return;
    const name = frame.querySelector(".att-sheet thead th");
    const visibleLeft = name.getBoundingClientRect().right;
    frame.scrollLeft += today.getBoundingClientRect().left - visibleLeft - 8;
  }

  const sheetFrame = "#attendance-sheet .sheet-frame";
  document.addEventListener("DOMContentLoaded", function () {
    showToday(document.querySelector(sheetFrame));
  });

  // Whole-sheet refreshes replace the scroll container. Cell updates leave it in place.
  const scrollBeforeSwap = new WeakMap();
  document.addEventListener("htmx:beforeSwap", function ({ detail }) {
    if (detail.target.id !== "attendance-sheet" || !detail.shouldSwap) return;
    const frame = document.querySelector(sheetFrame);
    if (frame) scrollBeforeSwap.set(detail.xhr, { left: frame.scrollLeft, top: frame.scrollTop });
  });
  document.addEventListener("htmx:afterSwap", function ({ detail }) {
    if (detail.target.id !== "attendance-sheet") return;
    const frame = document.querySelector(sheetFrame);
    if (!frame) return;
    const previous = scrollBeforeSwap.get(detail.xhr);
    if (previous) {
      frame.scrollLeft = previous.left;
      frame.scrollTop = previous.top;
    } else {
      showToday(frame);
    }
  });
})();
