// Print button handler (data-print): opens the browser print dialog without
// inline onclick handlers (CSP).
(() => {
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-print]");
    if (!button) return;
    window.print();
  });
})();
