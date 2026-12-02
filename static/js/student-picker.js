(() => {
  if (!window.htmx) return;

  function enhance(picker) {
    const fallback = picker.querySelector("[data-picker-fallback]");
    const select = fallback.querySelector("select");
    const label = picker.querySelector("[data-picker-label]");
    const selection = picker.querySelector("[data-picker-selection]");
    const chosenName = picker.querySelector("[data-picker-name]");
    const change = picker.querySelector("[data-picker-change]");
    const search = picker.querySelector("[data-picker-search]");
    const input = search.querySelector("input");
    const results = search.querySelector("[role=listbox]");
    const status = search.querySelector("[data-picker-empty]");
    const form = select.form;
    let active = -1;
    let dismissed = false;
    let renderedQuery = "";

    function highlight(index) {
      if (active >= 0) results.children[active]?.setAttribute("aria-selected", "false");
      active = index;
      const option = results.children[active];
      if (option) {
        option.setAttribute("aria-selected", "true");
        input.setAttribute("aria-activedescendant", option.id);
        option.scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function close() {
      highlight(-1);
      results.hidden = true;
      input.setAttribute("aria-expanded", "false");
      status.textContent = "";
    }

    function open() {
      results.hidden = !results.children.length;
      input.setAttribute("aria-expanded", String(!results.hidden));
      status.textContent = results.hidden ? status.dataset.message : "";
    }

    function showSelection() {
      close();
      results.replaceChildren();
      input.value = "";
      const option = select.selectedOptions[0];
      selection.hidden = !option?.value;
      search.hidden = !selection.hidden;
      label.htmlFor = search.hidden ? change.id : input.id;
      chosenName.textContent = option?.value ? option.text : "";
    }

    function choose(option) {
      const previous = select.value;
      select.value = option.dataset.studentId;
      showSelection();
      if (select.value !== previous) select.dispatchEvent(new Event("change", { bubbles: true }));
      change.focus();
    }

    picker.addEventListener("htmx:beforeRequest", (event) => {
      if (event.target === input && (dismissed || !input.value.trim())) event.preventDefault();
    });
    results.addEventListener("htmx:beforeSwap", (event) => {
      const query = event.detail.requestConfig.parameters.picker_q;
      if (dismissed || query !== input.value) event.detail.shouldSwap = false;
    });
    results.addEventListener("htmx:afterSwap", () => {
      renderedQuery = input.value;
      Array.from(results.children).forEach((option) => {
        option.id = results.id + "-" + option.dataset.studentId;
      });
      open();
    });
    input.addEventListener("input", () => {
      dismissed = false;
      close();
    });
    input.addEventListener("blur", () => {
      dismissed = true;
      close();
    });
    input.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "Escape" && (select.value || (!dismissed && input.value.trim()))) {
        event.preventDefault();
        event.stopPropagation();
        dismissed = true;
        if (select.value) {
          showSelection();
          change.focus();
        } else {
          close();
        }
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (!results.hidden && active >= 0) choose(results.children[active]);
      } else if ((event.key === "ArrowDown" || event.key === "ArrowUp")
        && renderedQuery === input.value && results.children.length) {
        event.preventDefault();
        dismissed = false;
        open();
        const last = results.children.length - 1;
        const next = event.key === "ArrowDown" ? Math.min(last, active + 1)
          : active < 0 ? last : Math.max(0, active - 1);
        highlight(next);
      }
    });
    results.addEventListener("mousedown", (event) => event.preventDefault());
    results.addEventListener("click", (event) => {
      const option = event.target.closest("[data-student-id]");
      if (option) choose(option);
    });
    change.addEventListener("click", () => {
      selection.hidden = true;
      search.hidden = false;
      label.htmlFor = input.id;
      input.focus();
    });
    select.addEventListener("change", () => {
      const dependent = form.querySelector("[data-student-dependent]");
      // The old checkboxes belong to the previous student until the fragment arrives.
      dependent?.querySelectorAll("input[type=checkbox]").forEach((checkbox) => {
        checkbox.disabled = true;
      });
    });

    change.id = select.id + "_change";
    chosenName.id = select.id + "_choice";
    change.setAttribute("aria-describedby", chosenName.id);
    showSelection();
    fallback.hidden = true;
    const fallbackAction = form.querySelector("[data-picker-fallback-action]");
    if (fallbackAction) {
      fallbackAction.hidden = true;
      fallbackAction.disabled = true;
    }
    picker.querySelector("[data-picker-enhanced]").hidden = false;
    picker.dataset.pickerReady = "";
  }

  htmx.onLoad((root) => {
    const selector = "[data-student-picker]:not([data-picker-ready])";
    if (root.matches(selector)) enhance(root);
    root.querySelectorAll(selector).forEach(enhance);
  });
})();
