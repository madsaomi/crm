// Short forms in a modal window (apps/ui/modal.py, the <dialog id="modal"> of
// base.html). A link marked `data-modal` loads its page with the
// `X-CRM-Modal: 1` header into the dialog instead of navigating; the form
// inside posts back into the dialog (templates/ui/form.html), and a saved form
// answers with HX-Redirect, so the page the view chose opens as usual.
//
// A click with Ctrl / Cmd / Shift / the middle button still opens a new tab;
// without JavaScript the link is an ordinary link. Esc, the backdrop, the
// cross and any `data-modal-close` button close the dialog (Esc and the
// backdrop ask first when a form in it was changed); focus returns to
// the link that opened it. If the page cannot be loaded into the dialog
// (an error, no access), the browser simply opens it.
(() => {
  const HEADER = { "X-CRM-Modal": "1" };
  let opener = null;

  const dialog = () => document.getElementById("modal");
  const body = () => document.getElementById("modal-body");

  function focusFirstField() {
    const field = body().querySelector(
      "input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled])",
    );
    (field || body().querySelector("button, a[href]"))?.focus();
  }

  function open(link) {
    const box = dialog();
    if (!box || !window.htmx) return false;
    opener = link;
    window.htmx
      .ajax("GET", link.href, { target: "#modal-body", swap: "innerHTML", headers: HEADER })
      .then(() => {
        if (!body().childElementCount) return; // refused: htmx:responseError opens the page
        if (!box.open) box.showModal();
        focusFirstField();
      })
      .catch(() => window.location.assign(link.href));
    return true;
  }

  function close() {
    const box = dialog();
    if (box?.open) box.close();
  }

  // Esc or a click beside the window may be a slip: with a form filled in,
  // ask first (forms.js marks a changed form data-dirty). The cross and
  // «Cancel» close at once.
  function mayDiscard() {
    if (!body().querySelector("form[data-dirty]")) return true;
    return window.confirm(dialog().dataset.unsavedQuestion);
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-modal]");
    if (link) {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      if (open(link)) event.preventDefault();
      return;
    }
    if (event.target.closest("[data-modal-close]")) {
      close();
      return;
    }
    // A click on the backdrop lands on the <dialog> itself.
    if (event.target === dialog() && mayDiscard()) close();
  });

  document.addEventListener("DOMContentLoaded", () => {
    const box = dialog();
    if (!box) return;
    box.addEventListener("cancel", (event) => {
      if (!mayDiscard()) event.preventDefault();
    });
    box.addEventListener("close", () => {
      body().replaceChildren();
      // A live refresh may have replaced the link meanwhile: find its twin.
      const back =
        opener && !opener.isConnected
          ? document.querySelector(`a[data-modal][href="${opener.getAttribute("href")}"]`)
          : opener;
      back?.focus();
      opener = null;
    });
  });

  // An error answer (403, 404, 500) is not swapped by htmx: open the page itself.
  document.addEventListener("htmx:responseError", (event) => {
    if (event.detail.target?.id !== "modal-body") return;
    const url = event.detail.pathInfo?.requestPath;
    if (url) window.location.assign(url);
  });

  // After a form re-renders with errors, put the keyboard on the first field again.
  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target?.id === "modal-body" && dialog()?.open) {
      const invalid = body().querySelector("[aria-invalid=true]");
      if (invalid) invalid.focus();
      else focusFirstField();
    }
  });
})();
