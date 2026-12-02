// The applications board (templates/waitlist/board_columns.html): drag a card
// to another column. The drop POSTs the new status to the card's move URL
// (apps.waitlist.board.ApplicationMoveView): 204 — done, the board reloads its
// columns; a redirect — a reason is needed, the form opens; 400 — refused,
// the message is shown. The card's «⋯» menu does the same without a mouse.
document.addEventListener("alpine:init", () => {
  window.Alpine.data("applicationBoard", () => ({
    over: null,
    dragged: null,

    drag(event) {
      this.dragged = event.target.closest("[data-move-url]");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", this.dragged ? this.dragged.dataset.moveUrl : "");
    },

    async drop(event, status) {
      this.over = null;
      const card = this.dragged;
      this.dragged = null;
      if (!card || card.dataset.status === status) return;
      const headers = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
      const response = await fetch(card.dataset.moveUrl, {
        method: "POST",
        headers: { ...headers, "HX-Request": "true" },
        body: new URLSearchParams({ status, record_version: card.dataset.version }),
      });
      const redirect = response.headers.get("HX-Redirect");
      if (redirect) {
        window.location.assign(redirect);
        return;
      }
      if (!response.ok) window.alert(await response.text());
      window.htmx.trigger(document.getElementById("application-board"), "realtime-refresh");
    },
  }));
});
