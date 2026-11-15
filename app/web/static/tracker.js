// Drag a Tracker card to another lane: the same as choosing that lane in the card's "Move to" menu and pressing
// Move, so the server's checks are the same. Off on narrow screens (the lanes are drawers; the menu is the way).
if (window.Sortable && matchMedia("(width >= 40rem)").matches) {
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  for (const list of document.querySelectorAll(".board .cards")) {
    Sortable.create(list, {
      group: "tracker", draggable: ".tcard", filter: "button, select, input, label", preventOnFilter: false,
      delay: 150, delayOnTouchOnly: true, animation: reduced ? 0 : 150,
      onEnd({ item, from, to }) {
        if (from === to) return;
        const select = item.querySelector("select[name=to]");
        select.value = to.dataset.stage;
        select.form.requestSubmit();
      },
    });
  }
}

// Back (or forward) to this page can show it as a card was dropped on it, even when the move never went through:
// a page restored from the browser's cache is asked for again, so the lanes are the server's.
addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
