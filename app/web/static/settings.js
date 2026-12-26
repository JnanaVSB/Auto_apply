// The script of the Settings pages: tabs switched in place, old links, the search and the save bar. They work without
// it: every tab is a link and the server shows the chosen panel. A settings page of its own has no panels and no main
// form: there only the search runs, and every link is an ordinary one.
const tabs = [...document.querySelectorAll("nav.set-tabs a[data-tab]")];
const panels = [...document.querySelectorAll("div.set-panel[data-tab]")];
const form = document.getElementById("settings-form");  // missing while the settings file can't be read
const held = (event) => event.ctrlKey || event.metaKey || event.shiftKey || event.altKey;

// The groups of the old Settings page, for links and bookmarks to its #map-... and #group-... anchors.
const OLD_GROUPS = {
  "finding-jobs": "job-discovery",
  scoring: "scoring-ai",
  "writing-your-application": "application-writing",
  applying: "automation",
  "tracking-and-e-mail": "integrations",
  "running-on-its-own": "automation",
  devices: "integrations",
  "you-and-your-data": "advanced",
  "this-browser": "general",
};

// Narrow, the tabs scroll sideways: the open one is brought into view (the bar only, never the page).
function center() {
  const tab = tabs.find((one) => one.hasAttribute("aria-current"));
  if (tab) tab.parentElement.scrollLeft = tab.offsetLeft - (tab.parentElement.clientWidth - tab.offsetWidth) / 2;
}
center();

function show(slug) {
  if (!panels.some((panel) => panel.dataset.tab === slug)) slug = "general";
  for (const panel of panels) panel.hidden = panel.dataset.tab !== slug;
  for (const tab of tabs) {
    if (tab.dataset.tab === slug) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  center();
  if (!form) return;
  form.setAttribute("action", `/settings?tab=${slug}`);  // a save comes back to this tab
  place();
}

// General's own forms stand outside the main one, which shows there only its save bar, while changes wait.
function place() {
  form.hidden = !form.querySelector(".set-panel:not([hidden])") && !form.querySelector("[data-save-count]").textContent;
}

// Shows what the address asks for. A hash wins over ?tab; the main form and a hash that names no tab (#main) don't.
function follow() {
  const hash = location.hash.slice(1);
  const target = hash ? document.getElementById(hash) : null;
  const panel = target?.closest(".set-panel");
  const old = /^(?:map|group)-(.+)$/.exec(hash)?.[1];
  const named = hash === "map" ? "general" : OLD_GROUPS[old] ?? panel?.dataset.tab;
  const asked = new URLSearchParams(location.search).get("tab");
  let slug = named ?? asked;
  // "Back to the form" where the form has nothing to show: its first tab
  const inside = target && target === form ? [...form.querySelectorAll(".set-panel")].map((one) => one.dataset.tab) : [];
  if (inside.length && !inside.includes(slug)) slug = inside[0];
  // into the address, so a later #main or Back finds the tab it was on
  if (slug !== asked) history.replaceState(null, "", `/settings?tab=${slug}${location.hash}`);
  show(slug);
  if (panel || (target && target === form)) target.scrollIntoView();
}

// pushState leaves :target where it was; only a change of hash moves it, and one made here reloads nothing.
function go(slug, hash = "") {
  const address = `/settings?tab=${slug}`;
  history.pushState(null, "", address);
  if (document.querySelector(":target")) {  // or the old target would keep its tab shown and its row lit
    location.replace(`${address}#`);
    history.replaceState(null, "", address);
  }
  show(slug);
  if (hash) location.replace(address + hash);
}

if (panels.length) {
  for (const tab of tabs) {
    tab.addEventListener("click", (event) => {
      if (held(event)) return;  // opening it elsewhere stays the browser's
      event.preventDefault();
      if (!tab.hasAttribute("aria-current")) go(tab.dataset.tab);
    });
  }
  window.addEventListener("popstate", follow);
  window.addEventListener("hashchange", follow);

  // "Read again" comes back to plain /settings: the tab it was pressed on is noted and opened again, once.
  const KEPT = "settings-tab";
  for (const other of document.querySelectorAll('form[id^="read-"]')) {
    other.addEventListener("submit", () => {
      const slug = tabs.find((tab) => tab.hasAttribute("aria-current")).dataset.tab;
      // noted only once the page is really left: with unsaved typing you may choose to stay
      const note = () => sessionStorage.setItem(KEPT, slug);
      window.addEventListener("pagehide", note, { once: true });
      for (const type of ["pointerdown", "keydown"]) {  // still here and at work: you stayed
        document.addEventListener(type, () => window.removeEventListener("pagehide", note), { once: true });
      }
    });
  }
  const kept = sessionStorage.getItem(KEPT);
  if (kept && !location.hash && !new URLSearchParams(location.search).has("tab")) {
    sessionStorage.removeItem(KEPT);
    history.replaceState(null, "", `/settings?tab=${kept}`);
  }
  // a refused save: the tab is the server's (never General, which has none of the fields), whatever the address says
  if (form?.hasAttribute("data-refused")) history.replaceState(null, "", form.getAttribute("action"));
  follow();
}

const search = document.querySelector("[data-search]");
const box = search.querySelector("input");
const list = search.querySelector("[data-search-list]");
const results = [...list.querySelectorAll("li")];
for (const result of results) result.querySelector("a").tabIndex = -1;  // Tab goes past them: the arrows choose
list.tabIndex = -1;  // or the browser may stop on the scrolling list itself
search.hidden = false;

function light(result) {
  for (const other of results) other.setAttribute("aria-selected", other === result);
  if (result) box.setAttribute("aria-activedescendant", result.id);
  else box.removeAttribute("aria-activedescendant");
  result?.scrollIntoView({ block: "nearest" });
}

function unfold(open) {
  list.hidden = !open;
  box.setAttribute("aria-expanded", open);
  light(open ? results.find((result) => !result.hidden) : null);
}

function narrow() {
  const words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
  for (const result of results) {
    const known = result.querySelector("a").dataset.find;
    result.hidden = !words.every((word) => known.includes(word));
  }
  unfold(words.length > 0 && results.some((result) => !result.hidden));
}

box.addEventListener("input", narrow);
box.addEventListener("focus", narrow);  // back again after a click outside closed it
box.addEventListener("keydown", (event) => {
  const matches = results.filter((result) => !result.hidden);
  const at = matches.findIndex((result) => result.id === box.getAttribute("aria-activedescendant"));
  if (event.key === "Escape") {
    box.value = "";
    narrow();
  } else if (list.hidden) return;
  else if (event.key === "ArrowDown") light(matches[(at + 1) % matches.length]);
  else if (event.key === "ArrowUp") light(matches[(at - 1 + matches.length) % matches.length]);
  else if (event.key === "Enter") matches[at].querySelector("a").click();
  else return;
  event.preventDefault();
});
list.addEventListener("click", (event) => {
  const link = event.target.closest("a");
  if (!link || held(event)) return;
  box.value = "";
  narrow();
  const { pathname, hash } = new URL(link.href);
  if (!panels.length || pathname !== "/settings") return;  // a page of its own: just follow the link
  event.preventDefault();
  box.blur();
  go(link.dataset.tab, hash);
});
document.addEventListener("click", (event) => {
  if (!search.contains(event.target)) unfold(false);
});
search.addEventListener("focusout", (event) => {  // Tab leaves the list closed behind it
  if (!search.contains(event.relatedTarget)) unfold(false);
});
document.addEventListener("keydown", (event) => {
  const focused = document.activeElement;
  if (event.key !== "/" || held(event) || focused.matches("input, textarea, select") || focused.isContentEditable) return;
  event.preventDefault();
  box.focus();
});

if (form) {
  const told = form.querySelector("[data-save-count]");
  const cancel = form.querySelector("[data-save-cancel]");
  const save = form.querySelector("[data-save]");
  const words = save.textContent;

  const changed = (field) => {
    if (field.type === "checkbox" || field.type === "radio") return field.checked !== field.defaultChecked;
    if (!field.options) return field.value !== field.defaultValue;
    // a select with no option marked starts on its first
    const start = [...field.options].findIndex((option) => option.defaultSelected);
    return field.selectedIndex !== Math.max(start, 0);
  };
  const count = () => {
    const fields = [...form.elements].filter((field) => field.name && field.type !== "hidden" && changed(field));
    const number = new Set(fields.map((field) => field.name)).size;
    const text = number ? `${number} unsaved change${number === 1 ? "" : "s"}` : "";
    if (told.textContent !== text) told.textContent = text;  // said aloud only when it changes
    cancel.hidden = !number && !form.hasAttribute("data-refused");  // after a refused save: back to what is saved
    place();
  };

  form.addEventListener("input", count);
  form.addEventListener("change", count);
  cancel.addEventListener("click", () => {
    form.reset();  // also ends the leave-page question (unsaved.js)
    // after a refused save the boxes start from what was refused: the saved settings are loaded again
    if (form.hasAttribute("data-refused")) location.assign(form.getAttribute("action"));
    else count();
  });
  form.addEventListener("submit", () => { save.textContent = "Saving…"; });
  // also on a first load, where the browser may have put typing back
  window.addEventListener("pageshow", () => {
    save.textContent = words;
    count();
  });
  // The browser can't point at a field in a hidden tab: open the tab of the first one it refuses.
  form.addEventListener("invalid", ({ target }) => {
    const panel = target.closest(".set-panel");
    if (target === form.querySelector(":invalid") && panel.hidden) go(panel.dataset.tab);  // the address follows
  }, true);
}
