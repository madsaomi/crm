// The quick search dialog (Ctrl+K / ⌘K, or the «Поиск» button in the menu).
// base.html holds the markup; htmx fetches /search/?q=… into #search-results
// as the user types. Here: open / close, keep focus in the field, and move a
// highlighted option with Up / Down; Enter follows it (or the first one).
document.addEventListener("alpine:init", () => {
  window.Alpine.data("quickSearch", () => ({
    isOpen: false,
    active: -1,
    hasResults: false,
    returnTo: null,

    open() {
      if (this.isOpen) return;
      this.returnTo = document.activeElement;
      this.isOpen = true;
      this.$nextTick(() => {
        this.$refs.input.focus();
        this.$refs.input.select();
      });
    },

    close() {
      if (!this.isOpen) return;
      this.isOpen = false;
      this.active = -1;
      if (this.returnTo && this.returnTo.focus) this.returnTo.focus();
    },

    options() {
      return Array.from(this.$refs.results.querySelectorAll('[role="option"]'));
    },

    // A fresh result list (htmx swap) starts with nothing highlighted.
    reset() {
      this.active = -1;
      this.$refs.input.removeAttribute("aria-activedescendant");
      this.options().forEach((option, index) => {
        option.id = `search-option-${index}`;
      });
      this.hasResults = this.options().length > 0;
    },

    // Keep Tab inside the dialog (the page under the overlay is out of reach).
    trap(event) {
      const focusables = [this.$refs.input, ...this.options()];
      if (focusables.length < 2) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    },

    move(step) {
      const options = this.options();
      if (!options.length) return;
      this.active = (this.active + step + options.length) % options.length;
      options.forEach((option, index) => {
        const selected = index === this.active;
        option.setAttribute("aria-selected", selected ? "true" : "false");
        if (selected) {
          this.$refs.input.setAttribute("aria-activedescendant", option.id);
          option.scrollIntoView({ block: "nearest" });
        }
      });
    },

    go() {
      const options = this.options();
      const target = options[this.active] || options[0];
      if (target) window.location.assign(target.href);
    },
  }));
});
