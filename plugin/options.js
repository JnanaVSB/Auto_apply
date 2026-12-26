// The options page: it reads the pasted connect code, passes its key and place to the background part, and shows only
// whether a key is kept and where it goes. For another computer it first asks Chrome for that one address: Chrome only
// asks from a press, so that happens here, on the press, before anything else.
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

// The connect code as the dashboard gives it: a key alone (the dashboard on this computer), or address#key. The key's
// shape is background.js's KEY_SHAPE; the address, whatever stands before the #, must still pass the rule above.
const CODE = /^(?:([^#]*)#)?([A-Za-z0-9_-]{32,128})$/;

const WORDS = new Map([
  ["not-connected", "Not connected yet."],
  ["broken", "The kept address can't be used, so nothing is sent. If the dashboard there is older than this plugin, update it; otherwise open that dashboard on this computer, at the address in its Settings → Phone, make a new code in Settings → Browser plugin, and connect with it."],
  ["unreached", "A key is kept for another computer, but nothing answers there as a dashboard now, so nothing is sent: start the dashboard there, and check that the computer is awake and that Tailscale is on."],
  ["bad-key", "That doesn't look like a connect code. Copy it again, all of it, from Settings → Browser plugin."],
  ["bad-place", "The address in that code isn't one this plugin will use, so nothing was sent. Copy the code again from Settings → Browser plugin: for another computer it starts like https://laptop.tail0000.ts.net#"],
  ["kept-elsewhere", "Nothing was sent. This plugin is connected to another computer, and a code without an address is for the dashboard on this computer. To stay with the other computer, open its dashboard here, at the address in its Settings → Phone, and make the code there. If that dashboard gives a code without an address, update it first. To switch to the dashboard on this computer, press Connect again."],
  ["not-proven", "The address in that code didn't prove it is the dashboard that made it, so the key wasn't sent and nothing new was kept. Make a new code in your own dashboard, opened here at the address in its Settings → Phone (and update the dashboard if it is older than this plugin)."],
  ["no-permission", "Chrome's permission for that address wasn't given, so nothing new was kept. Press Connect again and allow it."],
  ["no-dashboard", "Can't reach a dashboard there, so nothing new was kept: start it. For another computer, check that it is awake, that Tailscale is on, and that the code starts with its address: one without is for this computer. To get one with it, make the code in the dashboard opened here at the address in its Settings → Phone. If that dashboard is older than this plugin, update it first."],
  ["no-key", "The dashboard doesn't know that code. Make a new one in Settings → Browser plugin."],
  ["wrong-plugin", "The key belongs to another plugin. Remove that browser in Settings → Browser plugin and add it again."],
  ["old-plugin", "This plugin is too old for the dashboard: update it."],
  ["storage", "The key couldn't be saved, so nothing new was kept. Try again."],
]);
const FAILED = "Something went wrong, so nothing new was kept. Try again.";
// Said once, right after a Connect to another computer: a pairing made weeks ago isn't "today"
const CHECK = "Now check it there: your dashboard's Settings → Browser plugin must show this browser as connected today, with this plugin's ID. If it doesn't, this plugin is talking to something else: make a new code there, connect with it, then remove the old entry there.";
const part = (id) => document.getElementById(id);
const key = part("key");
const line = part("status");
let told = ""; // the key last answered with "kept-elsewhere": a second press with that same one is the yes to switch
let used = false; // the first status can be slow: after a press it says nothing more

// Where a kept key goes, in words; after a press to another computer, the check too.
function draw(answer, pressed = false) {
  if (answer?.say !== "paired") {
    line.textContent = WORDS.get(answer?.say) ?? FAILED;
    return;
  }
  const place = typeof answer.place === "string" ? elsewhere(answer.place) : "";
  line.textContent = place ? `Connected: a key is kept for the dashboard at ${place}.` : "Connected: a key is kept for the dashboard on this computer.";
  if (pressed && place) line.textContent += ` ${CHECK}`;
}

async function ask(message, pressed = false) {
  const answer = await chrome.runtime.sendMessage(message).catch(() => undefined);
  if (pressed || !used) draw(answer, pressed);
  return answer;
}

// One press at a time: a second one waits for the first to be answered.
part("connect").addEventListener("click", async () => {
  used = true;
  part("connect").disabled = true;
  try {
    await connect();
  } finally {
    part("connect").disabled = false;
  }
});

// Runs straight from the press up to Chrome's question, so Chrome still counts it as the press.
async function connect() {
  const [, named, pasted] = CODE.exec(key.value.trim()) ?? [];
  const yes = told === pasted; // only right after "Nothing was sent", and only for that same code
  told = ""; // any press uses it up, also one that ends early
  const far = named !== undefined; // a # with nothing usable before it is refused, never taken for this computer
  const place = far ? elsewhere(named) : "";
  if (!pasted || (far && !place)) {
    line.textContent = WORDS.get(pasted ? "bad-place" : "bad-key");
    key.value = ""; // the box shows only dots: the next paste must not land behind this one
    return;
  }
  if (far) line.textContent = `Connecting to ${place}… If Chrome asks, allow it only if that is your own dashboard's address.`;
  // The one address, asked for on this press: Chrome shows its own question, and a refusal keeps nothing new.
  const allowed = far ? await chrome.permissions.request({ origins: [`${place}/*`] }).catch(() => false) : true;
  if (!allowed) {
    line.textContent = WORDS.get("no-permission");
    return;
  }
  const answer = await ask({ do: "pair", key: pasted, place, here: yes }, true);
  told = answer?.say === "kept-elsewhere" ? pasted : ""; // a yes is only for the answer just given
  // The code is shown once on the dashboard, so it stays in its box for another try on any other answer
  if (answer?.say === "paired") key.value = "";
  // Connect stays off a moment longer, so a double click can't be that yes
  if (told) await new Promise((done) => setTimeout(done, 1500));
}

ask({ do: "paired" });
