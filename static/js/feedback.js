// Feedback while the CRM is busy (base.html):
// - a thin bar at the top of the page while an htmx request or a page load runs
//   (shown only after 150 ms, so quick answers do not flash it);
// - a form that is being sent cannot be sent a second time (no double payments
//   or duplicate records after an impatient second click);
// - success messages fade out by themselves (errors and warnings stay);
// - an htmx action that failed (server error, no network) shows a notice;
// - an in-place update that lands on the sign-in page (signed out in another
//   tab, session over) opens that page in full instead of pasting it in.
(function () {
  "use strict";

  const root = document.documentElement;
  let pending = 0;
  let timer = null;

  function start() {
    pending += 1;
    if (timer === null && !root.classList.contains("is-loading")) {
      timer = window.setTimeout(function () {
        timer = null;
        if (pending > 0) root.classList.add("is-loading");
      }, 150);
    }
  }

  function stop() {
    pending = Math.max(0, pending - 1);
    if (pending === 0) {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
      root.classList.remove("is-loading");
    }
  }

  document.addEventListener("htmx:beforeRequest", start);
  document.addEventListener("htmx:afterRequest", stop);

  // A full page load: a sent form or a followed link. The bar stays until the
  // next page replaces this one; coming back from the browser cache resets it.
  // Downloads (Excel export) keep the page, so the bar gives up after a while.
  let pageTimer = null;
  function pageLoading() {
    root.classList.add("is-loading");
    window.clearTimeout(pageTimer);
    pageTimer = window.setTimeout(function () {
      if (pending === 0) root.classList.remove("is-loading");
    }, 4000);
  }
  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("a[href]");
    if (!link || link.target || link.hasAttribute("download")) return;
    if (link.hasAttribute("data-modal") || link.hasAttribute("hx-get")) return;
    const url = new URL(link.href, window.location.href);
    if (url.origin !== window.location.origin || url.pathname.includes("export")) return;
    if (url.pathname === window.location.pathname && url.search === window.location.search) return;
    pageLoading();
  });
  window.addEventListener("pageshow", function () {
    pending = 0;
    root.classList.remove("is-loading");
    document.querySelectorAll("form[data-sending]").forEach(function (form) {
      delete form.dataset.sending;
    });
  });

  // One send per form. Forms that htmx sends are left to htmx (it queues them).
  document.addEventListener(
    "submit",
    function (event) {
      const form = event.target;
      if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
      if (form.hasAttribute("hx-post") || form.hasAttribute("hx-get") || form.target) return;
      const action = event.submitter?.getAttribute("formaction") || form.getAttribute("action") || "";
      if (action.includes("export")) return; // a download: the page stays
      if (form.method.toLowerCase() !== "post") {
        pageLoading();
        return;
      }
      if (form.hasAttribute("data-allow-resend")) return;
      pageLoading();
      if (form.dataset.sending) {
        event.preventDefault();
        return;
      }
      form.dataset.sending = "1";
    },
    false,
  );

  // Success messages leave after a few seconds; hovering or focusing one keeps it.
  function fadeLater(item) {
    let left = 6000;
    let started = Date.now();
    let handle = window.setTimeout(hide, left);
    function hide() {
      item.classList.add("message-leaving");
      window.setTimeout(function () {
        item.remove();
      }, 300);
    }
    function pause() {
      window.clearTimeout(handle);
      left -= Date.now() - started;
    }
    function resume() {
      started = Date.now();
      handle = window.setTimeout(hide, Math.max(left, 1500));
    }
    item.addEventListener("mouseenter", pause);
    item.addEventListener("mouseleave", resume);
    item.addEventListener("focusin", pause);
    item.addEventListener("focusout", resume);
  }

  function watchMessages(scope) {
    scope.querySelectorAll("[data-message-autohide]").forEach(function (item) {
      if (item.dataset.messageWatched) return;
      item.dataset.messageWatched = "1";
      if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) fadeLater(item);
      else window.setTimeout(function () { item.remove(); }, 8000);
    });
  }

  // A form sent back with errors: the cursor goes to the first field to fix.
  function focusFirstError(scope) {
    const summary = scope.querySelector("[data-form-errors]");
    if (!summary) return;
    const form = summary.closest("form");
    const field = form && form.querySelector('[aria-invalid="true"]:not([type=hidden])');
    if (field) field.focus({ preventScroll: false });
  }

  document.addEventListener("DOMContentLoaded", function () {
    watchMessages(document);
    focusFirstError(document);
  });
  document.addEventListener("htmx:afterSettle", function (event) {
    watchMessages(event.target);
    focusFirstError(event.target);
  });

  // A failed in-place action. htmx swaps nothing on a 4xx/5xx and nothing when the
  // network is down, so without this the old value stays and looks saved.
  // Errors stay until closed, like error messages. Live refreshes (realtime.js)
  // are left out: they retry on the next notice and nobody asked for them.
  function requestError(event, offline) {
    const region = document.getElementById("request-error");
    if (!region) return;
    const detail = event.detail || {};
    const config = detail.requestConfig || {};
    const elt = config.elt || event.target;
    if (elt instanceof Element && elt.matches("[data-live-topics]")) return;
    // Other regions refreshed by a realtime notice (the student timeline) count as live too.
    if (String(config.triggeringEvent?.type || "").startsWith("realtime")) return;
    const status = detail.xhr ? detail.xhr.status : 0;
    // A refused form in the modal opens as its own page (modal.js).
    if (!offline && detail.target?.id === "modal-body") return;
    const saving = (config.verb || "get").toLowerCase() !== "get";
    let text;
    if (!offline && status === 403) text = region.dataset.denied;
    else if (!saving) text = region.dataset.loadFailed;
    else text = offline ? region.dataset.offline : region.dataset.failed;
    // Shown again, so it rises above a modal window opened since. An open modal
    // makes the rest of the page inert, so the notice moves into it (the close
    // button must still work); the popover draws it on top either way.
    if (region.hidePopover && region.matches(":popover-open")) region.hidePopover();
    const host = document.querySelector("dialog#modal[open]") || document.body;
    if (region.parentElement !== host) host.append(region);
    region.hidden = false;
    region.showPopover?.();
    const holder = region.querySelector("[data-request-error-text]");
    holder.textContent = "";
    // Set after showing, so screen readers announce it (also a repeat of the same text).
    window.setTimeout(function () {
      holder.textContent = text;
    }, 50);
  }
  document.addEventListener("htmx:responseError", function (event) {
    requestError(event, false);
  });
  document.addEventListener("htmx:sendError", function (event) {
    requestError(event, true);
  });
  document.addEventListener("htmx:timeout", function (event) {
    requestError(event, true);
  });

  // Signed out: the server answers an htmx request with a redirect to the
  // sign-in page, the browser follows it and htmx would swap that page into a
  // table cell or empty a live list. Open it in full instead; ``next`` is this
  // page, not the fragment or POST URL the request went to.
  document.addEventListener("htmx:beforeSwap", function (event) {
    const loginUrl = document.body.dataset.loginUrl;
    const responseUrl = event.detail.xhr && event.detail.xhr.responseURL;
    if (!loginUrl || !responseUrl || window.location.pathname === loginUrl) return;
    if (new URL(responseUrl, window.location.href).pathname !== loginUrl) return;
    event.detail.shouldSwap = false;
    window.location.assign(
      loginUrl + "?next=" + encodeURIComponent(window.location.pathname + window.location.search),
    );
  });

  // The close button on any message; the error notice is kept for the next failure.
  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-message-close]");
    if (button) button.closest("li")?.remove();
    if (event.target.closest("[data-request-error-close]")) {
      const region = document.getElementById("request-error");
      if (region.hidePopover && region.matches(":popover-open")) region.hidePopover();
      region.hidden = true;
    }
  });
})();
