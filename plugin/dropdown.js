// Custom drop-downs: a list the site draws itself, that follows the standard combobox pattern (a box naming its list by
// aria-controls or aria-owns) or, on a board whose file says how it shows a pick, that way. The answer's words
// go into the drop-down's text box, which opens its list, and the one option with those whole words gets a press. It
// loads before page.js, so it uses page.js only when called.
const MENU_MS = 2000;
// At the start only: "Are you allowed to work in this country?" is a yes or no; a question that starts with a place is
// the site's long list, so it's left
const PLACE = /^\W*(?:country|location|city|state|province|region)\b/i;
// A click on an option runs these too, if the option is one or sits inside one in the page's plain tree
const PRESSES = "a, area, button, input, label, select, summary, textarea, [role=button], [role=link]";

// What it shows as picked, "" when it says nothing is, and undefined when it can't say: the text box holds typed words.
// A board that says how its drop-down is drawn is read by that: the control must be this box's own, inside the form, as a
// part round the form or round other boxes isn't one drop-down. Any other combobox that names its list is read by the
// option its list marks as chosen: its own text box also holds the words the plugin typed.
function shownPick(box, root) {
  const shape = BOARD.dropdown;
  if (!shape) return namesList(box) ? markedPick(box, root) : undefined;
  const control = box.closest(shape.control);
  const own = control && control !== root && root.contains(control);
  if (!own || control.querySelectorAll("input, select, textarea").length !== 1) return undefined;
  const picked = control.querySelector(shape.picked);
  if (picked) return picked.textContent;
  return control.querySelector(shape.empty) ? "" : undefined;
}

// The option the widget itself marks as chosen, never the words typed into its box.
// An option the box's own highlight points at is only under the cursor, not chosen.
const markedPick = (box, root) =>
  optionsOf(box, root).find(
    (option) => option.getAttribute("aria-selected") === "true" && option.id !== box.getAttribute("aria-activedescendant"),
  )?.textContent ?? "";
const namesList = (box) => Boolean(box.getAttribute("aria-controls") || box.getAttribute("aria-owns"));

// Only the list the box itself names, by exact id, from aria-controls or aria-owns, in this document and apart from the
// box. Inside the form any list will do; outside it, only one that says it is a listbox. A box naming none has no options.
function optionsOf(box, root) {
  for (const name of ["aria-controls", "aria-owns"]) {
    const id = box.getAttribute(name);
    const list = id ? document.getElementById(id) : null;
    const apart = list && list !== root && !list.contains(box);
    if (apart && (root.contains(list) || list.getAttribute("role") === "listbox")) return [...list.querySelectorAll("[role=option]")];
  }
  return [];
}

async function menuShown(box, root) {
  const ends = Date.now() + MENU_MS;
  while (Date.now() < ends && !optionsOf(box, root).length) await wait(LOOK_MS);
}

// A click also runs through what an option is slotted into, and a closed part can't be read, so any shadow part counts.
function wouldPress(option) {
  if (option.closest(PRESSES)) return true;
  for (let node = option; node; node = node.parentElement) {
    if (chrome.dom.openOrClosedShadowRoot(node)) return true;
  }
  return false;
}

function allowed(option, box, root) {
  if (!option.isConnected || !optionsOf(box, root).includes(option) || wouldPress(option)) return false;
  return option.checkVisibility(SEEN) && option.getAttribute("aria-disabled") !== "true";
}

// Some lists pick on one and some on the other. Both go to the option itself, at no point on the screen, so nothing
// drawn over it can take the click, and an option below the screen's edge is still reached. The page's own mousedown
// can move the option, into a button or a link, so it's asked again before the click. A site that wants a real press
// won't take this: the read-back says so.
function press(option, box, root) {
  option.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
  if (!allowed(option, box, root)) return false;
  option.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  return true;
}

// Every option counts, fakes too, so a fake beside a real one is two alike. A stop seen here leaves this field;
// `fillLines` then makes the stop.
async function choose(line, box, root) {
  await menuShown(box, root);
  if (stopHere(landedAt(), box)) return "cant-set";
  const option = only(optionsOf(box, root), (found) => found.textContent, line.value);
  if (!option) return "no-choice";
  if (!allowed(option, box, root) || !press(option, box, root)) return "cant-set";
  return undefined;
}

// Blur is what closes the list, as no key is ever raised. After a pick the box is the site's, so its text stays.
async function pick(line, box, root) {
  const shown = shownPick(box, root);
  const locked = closed(box) || box.getAttribute("aria-readonly") === "true";
  if (line.kind !== "single" || locked || shown === undefined) return "custom";
  if (PLACE.test(line.key) || PLACE.test(question(box))) return "place";
  if (same(line.value, shown)) return undefined;
  if (!BOARD.dropdown && box.value.trim() !== "") return "has-text"; // a value the box already holds is never written over
  let why = "cant-set"; // until set, so an exception still clears the words
  box.focus();
  try {
    why = setText(box, line.value) ?? (await choose(line, box, root));
    return why;
  } finally {
    if (why) setText(box, "");
    box.blur();
  }
}
