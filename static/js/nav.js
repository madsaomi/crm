// Fold the left menu to icons and back (the button at the bottom of the
// sidebar, templates/base.html). The choice is kept in the `nav_collapsed`
// cookie for a year: apps/ui/context_processors.py reads it, so the next page
// is drawn folded from the start, without a flash of the wide menu.
// Only the desktop sidebar folds; the phone drawer stays as it is.
(() => {
  const COOKIE = "nav_collapsed";
  const YEAR = 60 * 60 * 24 * 365;

  function apply(button, collapsed) {
    document.documentElement.classList.toggle("nav-collapsed", collapsed);
    const label = collapsed ? button.dataset.expandLabel : button.dataset.collapseLabel;
    button.setAttribute("aria-expanded", String(!collapsed));
    button.setAttribute("aria-label", label);
    button.title = label;
    document.cookie = `${COOKIE}=${collapsed ? 1 : 0}; path=/; max-age=${YEAR}; SameSite=Lax`;
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-nav-toggle]");
    if (!button) return;
    apply(button, !document.documentElement.classList.contains("nav-collapsed"));
  });
})();
