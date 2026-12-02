// A small popup menu behind a button (the attendance sheet's cells and column
// headers). All the wiring lives here; the markup only names its parts:
//
//   <div x-data="popupMenu()" x-bind="root">
//     <button type="button" id="…-trigger" x-ref="trigger" x-bind="trigger" aria-label="…">…</button>
//     <div id="…-menu" x-ref="menu" x-bind="menu" x-cloak role="menu"
//          aria-labelledby="…-trigger" class="menu">…items with role="menuitem…"…</div>
//   </div>
//
// Keyboard: Enter / Space on the trigger open the menu and focus the checked
// (or first) item; Up / Down / Home / End move; Esc closes and returns focus to
// the trigger; Tab closes. The menu is placed `fixed` next to the trigger and
// flips up / left near the window's edges, so a scrolling sheet never clips it.
// popupMenu(true) focuses the trigger once started: a cell swapped in by htmx
// after a choice keeps the keyboard where it was.
document.addEventListener("alpine:init", () => {
  window.Alpine.data("popupMenu", (refocus = false, dialog = false) => ({
    open: false,
    top: 0,
    left: 0,

    init() {
      if (refocus) this.$nextTick(() => this.$refs.trigger.focus());
    },

    root: {
      "@keydown.escape.prevent.stop"() {
        this.close();
      },
      "@click.outside"() {
        this.close(false);
      },
      "@scroll.window.capture"() {
        this.close(false);
      },
    },

    trigger: {
      "aria-haspopup": dialog ? "dialog" : "menu",
      ":aria-expanded"() {
        return this.open.toString();
      },
      ":aria-controls"() {
        return this.$refs.menu.id;
      },
      "@click"() {
        this.toggle();
      },
    },

    menu: {
      "x-show"() {
        return this.open;
      },
      ":style"() {
        return `top: ${this.top}px; left: ${this.left}px`;
      },
      ...(dialog ? {} : {
        "@keydown.down.prevent"() {
          this.move(1);
        },
        "@keydown.up.prevent"() {
          this.move(-1);
        },
        "@keydown.home.prevent"() {
          this.edge(false);
        },
        "@keydown.end.prevent"() {
          this.edge(true);
        },
        "@keydown.tab"() {
          this.close(false);
        },
      }),
    },

    toggle() {
      if (this.open) this.close();
      else this.show();
    },

    show() {
      this.open = true;
      this.$nextTick(() => {
        const edge = 8;
        const rect = this.$refs.trigger.getBoundingClientRect();
        const menu = this.$refs.menu;
        let left = rect.left;
        let top = rect.bottom + 4;
        if (left + menu.offsetWidth > window.innerWidth - edge) {
          left = Math.max(edge, rect.right - menu.offsetWidth);
        }
        if (top + menu.offsetHeight > window.innerHeight - edge) {
          top = Math.max(edge, rect.top - menu.offsetHeight - 4);
        }
        this.left = left;
        this.top = top;
        if (dialog) {
          menu.querySelector("[data-popup-focus]")?.focus();
        } else {
          const items = this.items();
          (items.find((item) => item.getAttribute("aria-checked") === "true") || items[0])?.focus();
        }
      });
    },

    close(returnFocus = true) {
      if (!this.open) return;
      this.open = false;
      if (returnFocus) this.$refs.trigger.focus();
    },

    items() {
      return [...this.$refs.menu.querySelectorAll('[role^="menuitem"]')];
    },

    move(step) {
      const items = this.items();
      if (!items.length) return;
      const index = items.indexOf(document.activeElement);
      items[(index + step + items.length) % items.length].focus();
    },

    edge(last) {
      const items = this.items();
      items[last ? items.length - 1 : 0]?.focus();
    },
  }));
});
