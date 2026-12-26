// The background part: the only part with the key, the ticket and the kept address. It logs nothing.
// The dashboard on this computer
const HERE = "http://127.0.0.1:8765";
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
const PROTOCOL = 1;
const TRIES = 6;
const WAIT_MS = 500;
const KEY_SHAPE = /^[A-Za-z0-9_-]{32,128}$/;
const JOB_PAGE = /^\/jobs\/\d+$/;
const TRUSTED = { accessLevel: "TRUSTED_CONTEXTS" };
const NO_DASHBOARD = { status: 0, body: { error: "no-dashboard" } };
const NOT_PAIRED = { status: 401, body: { error: "no-key" } }; // no key kept: nothing is sent anywhere
const PROOF_LABEL = "auto_apply proof v1"; // the same words in app/web/plugin.py
// A call not answered in time counts as "can't reach the dashboard": an asleep computer on Tailscale drops it silently.
// The resume PDF gets longer, as it can be large on a slow link, but stays under 30 s: Chrome ends a service worker
// whose fetch has no answer by then, and the page would get no answer at all.
const LIMIT_MS = 15_000;
const FILE_LIMIT_MS = 25_000;
const PRESS_MS = 2 * 60_000; // how long after your press of Submit the page it moves on to counts
const MANIFEST = chrome.runtime.getManifest();
const FORM_ORIGINS = new Set(MANIFEST.content_scripts.flatMap((script) => script.matches.map(originOf)));
const POPUP_PAGE = chrome.runtime.getURL("popup.html");
const OPTIONS_PAGE = chrome.runtime.getURL("options.html");
const READ_STATES = new Set(["reread", "clicked"]);
const MODES = new Set(["fill", "read"]);
// The fill has ended, or this browser was removed
const NO_FILL = new Set(["no-ticket", "no-key", "wrong-plugin"]);
// By tab, a press still on its way to the app, so that a tab leaving says so after it. This is only in memory: a worker
// that restarted has none, and then a thank-you address can be missed, which records nothing.
const pressing = new Map();

function originOf(address) {
  try {
    return new URL(address).origin;
  } catch {
    return "";
  }
}

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const recordName = (tabId) => `tab:${tabId}`;
const keep = (tabId, record) => chrome.storage.session.set({ [recordName(tabId)]: record });
const flag = (tabId, text) => chrome.action.setBadgeText({ tabId, text });
const inProgress = (record) => Boolean(record?.ticket) && !record.said?.state && !record.said?.problem;

// After a reload the form may be empty, but a check or a limit shows again, so its own words stay.
function afterReload(said) {
  const word = said?.kind ?? said?.problem;
  return { problem: ["bot-check", "limit"].includes(word) ? word : "reloaded" };
}

function saidHere(record, here) {
  if (!here) return undefined;
  if (record.said?.state) return afterReload(record.said);
  return record.said;
}

async function recordOf(tabId) {
  const name = recordName(tabId);
  return (await chrome.storage.session.get(name))[name];
}

// Where a kept key goes: this computer, or the one address kept with it, checked again each time it is read. Another
// computer must also have proved it holds this key (proves, below), and what was proved is kept as this key's id at
// that place (seal), so it never vouches for another key or address. A pair without a matching seal (kept by 0.2.0)
// is proved before its next call, without its key and with no press. That only stops a place that can't make the
// proof: a wrong place that got the key with 0.2.0 holds it, so it passes; only a new key ends that. A refused proof
// leaves the pair unusable; an unreachable one waits. This computer needs no proof: whatever answers on its port 8765
// gets the key, as before (an accepted risk, in the guide).
async function pairing() {
  const { key, place, proven } = await chrome.storage.local.get(["key", "place", "proven"]);
  const base = place ? elsewhere(place) : HERE;
  if (!key || !base) return {};
  const made = base === HERE ? "" : await seal(key, base);
  const outcome = base === HERE || proven === made ? "proved" : await proves(base, key);
  if (outcome === "proved" && base !== HERE && proven !== made) await chrome.storage.local.set({ proven: made });
  if (outcome === "unreachable") return { base, unreachable: true }; // no key in it: it goes nowhere yet
  return outcome === "proved" ? { key, base } : {};
}

const hex = (bytes) => Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
const sha256 = async (text) => hex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
// A kept key's short, non-secret id, from its hash, as the dashboard makes it (key_id in app/web/plugin.py)
const kidOf = async (stored) => (await sha256(`${PROOF_LABEL}|id|${stored}`)).slice(0, 16);
// What a proof was made for: this key's id at this place
const seal = async (key, base) => `${await kidOf(await sha256(key))}@${base}`;

// Asks `base` to prove, before the key is sent, that it already holds this key and is the host dialed: it must
// answer HMAC-SHA-256, keyed by the key's SHA-256 (all the dashboard keeps), over a fresh random number and the host
// this plugin dialed. Only the key's own dashboard can, and only at that host: one that passes the number on to the
// real dashboard gets the real dashboard's host in it, which isn't the one dialed. The key itself never goes.
async function proves(base, key) {
  const stored = await sha256(key);
  const kid = await kidOf(stored);
  const nonce = hex(crypto.getRandomValues(new Uint8Array(32)));
  const answer = await send(base, "proof", { kid, nonce }, "");
  if (answer.status === 0) return "unreachable";
  const sent = answer.status === 200 ? answer.body?.proof : undefined;
  if (typeof sent !== "string" || sent.length !== 64) return "refused";
  const text = new TextEncoder();
  const secret = await crypto.subtle.importKey("raw", text.encode(stored), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const wanted = hex(await crypto.subtle.sign("HMAC", secret, text.encode(`${PROOF_LABEL}|${nonce}|${new URL(base).host}`)));
  let differ = 0;
  for (let at = 0; at < 64; at += 1) differ |= wanted.charCodeAt(at) ^ sent.charCodeAt(at); // every character, always
  return differ === 0 ? "proved" : "refused";
}

// Every call once paired.
async function call(route, body) {
  const { key, base, unreachable } = await pairing();
  if (unreachable) return NO_DASHBOARD;
  return key ? send(base, route, body, key) : NOT_PAIRED;
}

async function send(base, route, body, key) {
  try {
    const answer = await fetch(`${base}/plugin/${route}`, {
      method: "POST",
      credentials: "omit",
      redirect: "error",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...(key ? { Authorization: `Bearer ${key}` } : {}) },
      body: JSON.stringify({ ...body, protocol: PROTOCOL }),
      signal: AbortSignal.timeout(route === "file" ? FILE_LIMIT_MS : LIMIT_MS),
    });
    return { status: answer.status, body: await answer.json() };
  } catch {
    return NO_DASHBOARD;
  }
}

// A tab's record once its ticket has gone. The press went with it: what came of it isn't known here.
function noTicket({ address, said }) {
  const { looks, ...rest } = said ?? {};
  return { address, said: rest };
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return tab;
}

async function onForm(tabId, record) {
  const tab = await chrome.tabs.get(tabId);
  return tab.url === record.address;
}

// The press and the tab race each other, so the ticket may not exist yet.
async function askForTicket(address) {
  for (let tries = 1; ; tries += 1) {
    const answer = await call("start", { address });
    if (answer.body.error !== "no-ticket" || tries === TRIES) return answer;
    await wait(WAIT_MS);
  }
}

async function open(message, sender) {
  const tabId = sender.tab.id;
  const address = sender.tab.url;
  const record = await recordOf(tabId);
  const { key } = await pairing();
  const here = record?.address === address;
  if (record?.ticket && here && record.answered) {
    await keep(tabId, { ...record, said: afterReload(record.said) });
    return { go: false };
  }
  if (record?.ticket && here) {
    // `said: {}` is what inProgress reads: the fill is running again
    await keep(tabId, { ...record, said: {} });
    return { go: true };
  }
  if (record?.ticket) {
    await call("report", { ticket: record.ticket, state: "stopped", kind: "unexpected-page", values: [], left: [] });
  }
  const said = saidHere(record, here);
  await keep(tabId, { address, said });
  if (!key) return { go: false };
  const answer = await askForTicket(address);
  if (answer.status === 200 && MODES.has(answer.body.mode) && typeof answer.body.ticket === "string") {
    const { ticket, mode } = answer.body;
    const thanks = answer.body.thanks ?? null;
    await keep(tabId, { ticket, mode, address, slots: [], answered: false, thanks, said: {} });
    return { go: true };
  }
  const problem = answer.body.error ?? "app-error";
  await keep(tabId, { address, said: problem === "no-ticket" && said ? said : { problem } });
  return { go: false };
}

// The app's own words for each answer it kept out: still checked and cut here, and only ever shown as text.
function notSent(found) {
  const shown = Array.isArray(found?.shown) ? found.shown : [];
  const lines = shown.filter((line) => typeof line?.question === "string" && typeof line?.what === "string");
  return {
    count: Number.isInteger(found?.count) ? found.count : 0,
    shown: lines.slice(0, 101).map((line) => ({ question: line.question.slice(0, 300), what: line.what.slice(0, 300) })),
  };
}

async function form(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  if (!record?.ticket || !Array.isArray(message.fields)) return { stop: "known" };
  if (!(await onForm(tabId, record))) return { stop: "report" };
  const answer = await call("form", { ticket: record.ticket, fields: message.fields });
  const latest = await recordOf(tabId); // the tab can leave during the call, and an old copy would bring its ticket back
  if (latest?.ticket !== record.ticket) return { stop: "known" };
  const { go, pack, reason, error } = answer.body;
  if (answer.status === 200 && go && pack.length > 0) {
    const slots = pack.filter((line) => line.kind === "file").map((line) => line.value.slot);
    await keep(tabId, { ...record, answered: true, slots, unsent: notSent(answer.body.unsent) });
    return { pack };
  }
  if (answer.status === 200 && reason === "read") {
    await flag(tabId, "OK");
    await keep(tabId, { address: record.address, said: { problem: "read" } });
    return { stop: "known" };
  }
  if (answer.status === 400 || answer.status === 413) return { stop: "report" }; // it reports this, so the row isn't left open
  await flag(tabId, "!");
  if (error === "not-logged-in" || answer.status === 0 || answer.status >= 500) {
    await keep(tabId, { ...record, said: { problem: error ?? "app-error" } });
    return { stop: "wait" };
  }
  const problem = answer.status === 200 ? (reason ?? "nothing-to-fill") : (error ?? "app-error");
  await keep(tabId, { address: record.address, said: { problem } });
  return { stop: "known" };
}

// Questions that appeared after the first answer: the same guards as `form`, and only a pack comes back.
async function more(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  if (!record?.ticket || !record.answered || !Array.isArray(message.fields)) return {};
  if (!(await onForm(tabId, record))) return { stop: "report" };
  const answer = await call("more", { ticket: record.ticket, fields: message.fields });
  const latest = await recordOf(tabId);
  if (latest?.ticket !== record.ticket) return {};
  const { go, pack } = answer.body;
  if (answer.status !== 200 || !go || !Array.isArray(pack)) return {};
  await keep(tabId, { ...latest, unsent: notSent(answer.body.unsent) });
  return { pack };
}

async function file(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  if (!record?.ticket || !record.slots.includes(message.slot)) return { why: "no-file" };
  if (!(await onForm(tabId, record))) return { stop: "report" };
  const answer = await call("file", { ticket: record.ticket, slot: message.slot });
  const { name, data, error } = answer.body;
  if (answer.status === 200 && typeof name === "string" && typeof data === "string") return { name, data };
  if (error !== "no-ticket") return { why: "no-file" };
  await flag(tabId, "!");
  await keep(tabId, { address: record.address, said: { problem: "ended" } });
  return { stop: "known" };
}

async function done(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  if (!record?.ticket) return {};
  const { state, kind, values, left } = message;
  const body = { ticket: record.ticket, state, kind, values, left };
  const answer = await call("report", body);
  const latest = await recordOf(tabId); // as in `form`
  if (latest?.ticket !== record.ticket) return {};
  const unfilled = new Set(left.map((line) => line.key));
  const filled = new Set(values.map((line) => line.key).filter((key) => !unfilled.has(key))).size;
  const said = { state, kind, filled, left: unfilled.size, unsent: record.unsent, leftWhy: notSent(answer.body.left) };
  await flag(tabId, state === "filled" && answer.status === 200 ? "OK" : "!");
  const ended = state === "stopped" && answer.status === 200;
  await keep(tabId, ended ? { address: record.address, said } : { ...record, said });
  return {};
}

async function watch(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  const on = Boolean(record?.ticket && record.answered) && (await onForm(tabId, record));
  return { on };
}

function read(message, sender) {
  const going = sendRead(message, sender);
  if (message.state !== "clicked") return going;
  const tabId = sender.tab.id;
  const ended = going.catch(() => {}).finally(() => {
    if (pressing.get(tabId) === ended) pressing.delete(tabId);
  });
  pressing.set(tabId, ended);
  return going;
}

async function sendRead(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  const { state, values } = message;
  if (!record?.ticket || !READ_STATES.has(state) || !Array.isArray(values)) return { stop: true };
  // The tab may already be leaving after a press, and the address it happened on is what counts.
  const here = state === "clicked" ? sender.url === record.address : await onForm(tabId, record);
  if (!here) return { stop: true };
  const answer = await call("report", { ticket: record.ticket, state, values, left: [] });
  const latest = await recordOf(tabId); // the tab can leave during the call, and an old copy would bring its ticket back
  if (latest?.ticket !== record.ticket) return { stop: true };
  if (NO_FILL.has(answer.body.error)) {
    await keep(tabId, noTicket(latest));
    return { stop: true };
  }
  if (answer.status !== 200) {
    if (state === "reread") await keep(tabId, { ...latest, said: { ...latest.said, unsaved: true } });
    return {};
  }
  const looks = state === "clicked" ? { looks: true } : {};
  const pressed = state === "clicked" ? { clickedAt: Date.now() } : {};
  await keep(tabId, { ...latest, ...pressed, said: { ...latest.said, unsaved: false, ...looks } });
  return { kept: true };
}

async function saidThanks(tabId, record) {
  const body = { ticket: record.ticket, state: "thanked", values: [], left: [] };
  const answer = await call("report", body);
  if (answer.body.recorded !== true) return;
  await flag(tabId, "OK");
  const latest = await recordOf(tabId);
  if (latest) await keep(tabId, { ...latest, said: { ...latest.said, recorded: true } });
}

// After your press of Submit (less than 2 minutes before, as the dashboard checks again), the page the tab moved on to
// on the form's own site: its address without ? or #, never anything on the page. A reload of the form isn't one, nor
// is its own path with a / added, in capitals or with %XX for a letter. The dashboard trims what it keeps.
function movedOn(record, tab) {
  if (!record.clickedAt || Date.now() - record.clickedAt > PRESS_MS || originOf(tab.url) !== originOf(record.address)) return null;
  const went = new URL(tab.url);
  return pageOf(went.pathname) === pageOf(new URL(record.address).pathname) ? null : went.origin + went.pathname;
}

// A path as the dashboard compares it too (fills._page): each %XX read as that one character, no / at the end, in
// small letters.
function pageOf(path) {
  const read = path.replace(/%[0-9a-f]{2}/gi, (code) => String.fromCharCode(parseInt(code.slice(1), 16)));
  return read.replace(/\/+$/, "").toLowerCase();
}

function atThanksPage(record, tab) {
  if (!record.thanks || !record.clickedAt) return false;
  return originOf(tab.url) === originOf(record.address) && new URL(tab.url).pathname.endsWith(record.thanks);
}

async function leftForm(tabId, after = null) {
  const record = await recordOf(tabId);
  if (record?.ticket) await call("report", { ticket: record.ticket, state: "gone", values: [], left: [], ...(after ? { after } : {}) });
}

// No call and no wait between the look and the save, and the page that sent this is still there: the tab hasn't left.
async function moved(message, sender) {
  const tabId = sender.tab.id;
  const record = await recordOf(tabId);
  await keep(tabId, { ...record, address: record?.address ?? sender.tab.url, said: { problem: "moved" } });
  await flag(tabId, "!");
  return {};
}

async function status() {
  const tab = await activeTab();
  const { key, unreachable } = await pairing();
  if (unreachable) return { say: "no-dashboard" };
  if (!key) return { say: "not-connected" };
  if (!FORM_ORIGINS.has(originOf(tab?.url))) return { say: "no-form" };
  const record = await recordOf(tab.id);
  const said = record?.said;
  const answer = await call("known", { address: tab.url });
  if (answer.status !== 200) return { say: answer.body.error ?? "app-error", said };
  if (!answer.body.job) return { say: "no-job", said };
  const going = record?.mode === "read" ? "reading" : "filling";
  return { say: inProgress(record) ? going : "known", title: answer.body.title, company: answer.body.company, said };
}

async function fill() {
  const tab = await activeTab();
  const { key, unreachable } = await pairing();
  if (unreachable) return { say: "no-dashboard" };
  if (!key) return { say: "not-connected" };
  if (!FORM_ORIGINS.has(originOf(tab?.url))) return { say: "no-form" };
  const record = await recordOf(tab.id);
  if (inProgress(record)) return { say: "filling" };
  const answer = await call("fill", { address: tab.url });
  if (answer.status === 409 && answer.body.error === "not-ready") {
    const { base } = await pairing(); // the job's page on the dashboard that answered
    return { say: "not-ready", link: base && JOB_PAGE.test(answer.body.job) ? `${base}${answer.body.job}` : undefined };
  }
  if (answer.body.ok !== true) return { say: answer.body.error ?? "app-error" };
  if (record?.ticket) await keep(tab.id, noTicket(record)); // the press ended that fill
  try {
    const reply = await chrome.tabs.sendMessage(tab.id, { do: "begin" }, { frameId: 0 });
    return { say: reply?.moved ? "moved" : "filling" };
  } catch {
    return { say: "reload" };
  }
}

// A new key and its place, kept together only once that dashboard has answered; until then the old pair stays as it
// was and is used as before. "" is this computer; another place must pass the rule and have Chrome's permission,
// asked for on the options page's press. Once the new pair is kept, the permission for a place it replaced goes, and
// so do the tabs' records: nothing of the old dashboard's fills is sent to the new one. A key alone means this
// computer, so while another computer's address is kept it goes nowhere until a second press says so (`here`).
async function pair(message) {
  const { key, here, place } = message;
  if (typeof key !== "string" || !KEY_SHAPE.test(key)) return { say: "bad-key" };
  const base = place === "" ? HERE : elsewhere(place);
  if (!base) return { say: "bad-place" };
  const before = (await chrome.storage.local.get("place")).place ?? "";
  if (base === HERE && before && here !== true) return { say: "kept-elsewhere" };
  if (base !== HERE && !(await chrome.permissions.contains({ origins: [`${base}/*`] }))) return { say: "no-permission" };
  try {
    await chrome.storage.local.setAccessLevel(TRUSTED); // before the key is saved: until then a page's part could read it
  } catch {
    return { say: "storage" };
  }
  if (base !== HERE) {
    const outcome = await proves(base, key); // the key hasn't left yet: if this fails, nothing is kept
    if (outcome !== "proved") return { say: outcome === "unreachable" ? "no-dashboard" : "not-proven" };
  }
  const answer = await send(base, "hello", { version: MANIFEST.version }, key);
  if (answer.status !== 200 || answer.body.app !== "auto_apply" || answer.body.protocol !== PROTOCOL) {
    return { say: answer.body.error ?? "app-error" };
  }
  const kept = base === HERE ? "" : base;
  const made = await seal(key, base);
  try {
    await chrome.storage.local.set({ key, place: kept, proven: made });
    const now = await chrome.storage.local.get(["key", "place", "proven"]);
    if (now.key !== key || now.place !== kept || now.proven !== made) return { say: "storage" };
  } catch {
    return { say: "storage" };
  }
  const old = elsewhere(before); // only a place that passes the rule is named to Chrome
  if (old && old !== kept) await chrome.permissions.remove({ origins: [`${old}/*`] }).catch(() => {});
  if (before !== kept) await chrome.storage.session.clear().catch(() => {}); // the pair is kept whatever happens here
  return { say: "paired", place: kept };
}

// What the Connect page shows, read as every call reads it: a kept pair that can't be used is said to be broken.
async function paired() {
  const { key, base, unreachable } = await pairing();
  if (key) return { say: "paired", place: base === HERE ? "" : base }; // kept, and proved for another computer
  if (unreachable) return { say: "unreached" }; // kept, but nothing answers there as a dashboard yet: nothing is sent
  const kept = (await chrome.storage.local.get("key")).key; // only whether one is kept: a reply never holds a key
  return { say: kept ? "broken" : "not-connected" };
}

// Maps, not objects: `do` comes from outside, and "constructor" must find nothing.
const PAGE = new Map([
  ["open", open], ["form", form], ["more", more], ["file", file], ["done", done], ["moved", moved], ["watch", watch], ["read", read],
]);
const POPUP = new Map([["status", status], ["fill", fill]]);
const OPTIONS = new Map([["pair", pair], ["paired", paired]]);

function handlerFor(message, sender) {
  if (sender.id !== chrome.runtime.id) return undefined;
  if (sender.url === POPUP_PAGE) return POPUP.get(message?.do);
  if (sender.url === OPTIONS_PAGE) return OPTIONS.get(message?.do);
  if (sender.frameId === 0 && sender.tab?.url && FORM_ORIGINS.has(sender.origin)) return PAGE.get(message?.do);
  return undefined;
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const handler = handlerFor(message, sender);
  if (!handler) return false;
  handler(message, sender).then(reply, () => reply({}));
  return true;
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  await pressing.get(tabId);
  await leftForm(tabId);
  await chrome.storage.session.remove(recordName(tabId));
});

// A reload has the same address, so it isn't leaving. Off the form hosts the tab's address can't be seen, so a new status
// is what tells: `tab.url` is then empty.
chrome.tabs.onUpdated.addListener(async (tabId, change, tab) => {
  if (!change.url && !change.status) return;
  await pressing.get(tabId);
  const record = await recordOf(tabId);
  if (!record?.ticket || tab.url === record.address) return;
  if (atThanksPage(record, tab)) await saidThanks(tabId, record);
  await leftForm(tabId, movedOn(record, tab));
  const latest = await recordOf(tabId); // it may have landed on another form with a new ticket during that call
  if (latest?.ticket === record.ticket) await keep(tabId, noTicket(latest));
});

// The first time it is loaded there is no key yet, so it opens its Connect page; an update or a Reload only says hello.
chrome.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === "install") chrome.runtime.openOptionsPage();
  call("hello", { version: MANIFEST.version });
});

chrome.storage.local.setAccessLevel(TRUSTED).catch(() => {});
