// The options page: it passes the pasted key and the chosen place to the background part, and shows only whether a
// key is kept and where it goes. For another computer it first asks Chrome for that one address: Chrome only asks
// from a press, so that happens here, on the press, before anything else.
// Another computer of yours: its https address inside your Tailscale network, as Settings → Phone shows it. The same
// rule as the dashboard's phone address (app/config.py), a little stricter: plain ASCII only, a port up to 65535.
const PRINTABLE = /^[\x21-\x7e]+$/;
const TAILNET = /^https:\/\/(?:[a-z0-9-]+\.){2,}ts\.net(?::([1-9][0-9]{0,4}))?$/;

// What was typed, cleaned as the dashboard cleans the phone address (capitals, one last /), or "" if it isn't one.
function elsewhere(typed) {
  if (typeof typed !== "string" || !PRINTABLE.test(typed)) return "";
  const cleaned = typed.toLowerCase().replace(/\/$/, "");
  const found = TAILNET.exec(cleaned);
  if (!found || (found[1] && (found[1] === "443" || Number(found[1]) > 65535))) return "";
  return cleaned;
}

const WORDS = new Map([
  ["not-connected", "Not connected yet."],
  ["broken", "The kept address can't be used, so nothing is sent. If the dashboard there is older than this plugin, update it; otherwise add this browser again in Settings → Browser plugin for a new key, then press Connect with it and the address copied from Settings → Phone."],
  ["unreached", "A key is kept for another computer, but nothing answers there as a dashboard now, so nothing is sent: start the dashboard there, and check that the computer is awake and that Tailscale is on."],
  ["bad-key", "That doesn't look like a key. Copy it again from Settings → Browser plugin."],
  ["bad-place", "That address isn't one this plugin will use. Copy it from Settings → Phone: it looks like https://laptop.tail0000.ts.net, with nothing after it."],
  ["not-proven", "That address didn't prove it is the dashboard that gave you this key, so the key wasn't sent and nothing new was kept. Copy the address from Settings → Phone (and update the dashboard if it is older than this plugin)."],
  ["no-permission", "Chrome's permission for that address wasn't given, so nothing new was kept. Press Connect again and allow it."],
  ["no-dashboard", "Can't reach a dashboard there, so nothing new was kept: start it, and for another computer check that it is awake, that Tailscale is on and that the address is the one copied from Settings → Phone."],
  ["no-key", "The dashboard doesn't know that key. Add this browser again in Settings → Browser plugin."],
  ["wrong-plugin", "The key belongs to another plugin. Remove that browser in Settings → Browser plugin and add it again."],
  ["old-plugin", "This plugin is too old for the dashboard: update it."],
  ["storage", "The key couldn't be saved, so nothing new was kept. Try again."],
]);
const FAILED = "Something went wrong, so nothing new was kept. Try again.";
// Said once, right after a Connect to another computer: a pairing made weeks ago isn't "today"
const CHECK = "Now check it there: on the main laptop, Settings → Browser plugin must show this browser with today's date under Last connected and its Plugin ID. If it doesn't, this plugin is talking to something else: add this browser again there for a new key, press Connect with it and the address copied from Settings → Phone, then remove the old entry there.";
const part = (id) => document.getElementById(id);
const key = part("key");
const line = part("status");

// Where a kept key goes, in words, and the form set to match it; after a press to another computer, the check too.
function draw(answer, pressed = false) {
  if (answer?.say !== "paired") {
    line.textContent = WORDS.get(answer?.say) ?? FAILED;
    return;
  }
  const place = typeof answer.place === "string" ? elsewhere(answer.place) : "";
  line.textContent = place ? `Connected: a key is kept for the dashboard at ${place}.` : "Connected: a key is kept for the dashboard on this computer.";
  if (pressed && place) line.textContent += ` ${CHECK}`;
  part(place ? "far" : "here").checked = true;
  part("place").value = place;
}

async function ask(message, pressed = false) {
  const answer = await chrome.runtime.sendMessage(message).catch(() => undefined);
  draw(answer, pressed);
  return answer;
}

// An address typed means another computer; emptying the box changes nothing.
part("place").addEventListener("input", () => {
  if (part("place").value.trim()) part("far").checked = true;
});

// One press at a time: a second one waits for the first to be answered.
part("connect").addEventListener("click", async () => {
  part("connect").disabled = true;
  try {
    await connect();
  } finally {
    part("connect").disabled = false;
  }
});

// Runs straight from the press up to Chrome's question, so Chrome still counts it as the press.
async function connect() {
  const pasted = key.value.trim();
  const far = part("far").checked;
  const place = far ? elsewhere(part("place").value.trim()) : "";
  if (far && !place) {
    line.textContent = WORDS.get("bad-place");
    return;
  }
  // The one address, asked for on this press: Chrome shows its own question, and a refusal keeps nothing new.
  const allowed = far ? await chrome.permissions.request({ origins: [`${place}/*`] }).catch(() => false) : true;
  if (!allowed) {
    line.textContent = WORDS.get("no-permission");
    return;
  }
  const answer = await ask({ do: "pair", key: pasted, place }, true);
  // The key is shown once on the dashboard, so it stays in its box for another try on any other answer
  if (answer?.say === "paired" || answer?.say === "bad-key") key.value = "";
}

ask({ do: "paired" });
