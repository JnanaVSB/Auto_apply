// Copy and Show on Settings → Browser plugin. Without this script both buttons stay hidden and the address and the
// connect code are plain text to select. Nothing here sends or keeps what it copies.
function show(button, text, dots, shown) {
  text.hidden = !shown;
  dots.hidden = shown;
  button.textContent = shown ? "Hide" : "Show";
}

for (const button of document.querySelectorAll("button[data-show]")) {
  const text = document.getElementById(button.dataset.show);
  const dots = document.getElementById(`${button.dataset.show}-dots`);
  show(button, text, dots, false);
  button.hidden = false;
  button.addEventListener("click", () => show(button, text, dots, text.hidden));
}

for (const button of document.querySelectorAll("button[data-copy]")) {
  const text = document.getElementById(button.dataset.copy);
  const said = document.getElementById(`${button.dataset.copy}-said`);
  button.hidden = false;
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text.textContent);
      said.textContent = "Copied.";
    } catch {  // the clipboard is refused: select the text, shown, for the keyboard
      const eye = document.querySelector(`button[data-show="${button.dataset.copy}"]`);
      if (eye) show(eye, text, document.getElementById(`${button.dataset.copy}-dots`), true);
      getSelection().selectAllChildren(text);
      said.textContent = "Selected. Now press Ctrl+C (on a Mac, ⌘C).";
    }
  });
}
