// A click on an empty schedule cell opens the booking form for that half hour,
// with the room and date filled in. The cells are pointer shortcuts: the
// «Book a room» button remains the keyboard-accessible way in.
document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0) return;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const target = event.target instanceof Element ? event.target : null;
  const cell = target?.closest("[data-booking-href]");
  if (!cell || target.closest("a, button, input, select, textarea, label")) return;
  window.location.assign(cell.dataset.bookingHref);
});
