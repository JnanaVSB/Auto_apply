// The popup: it asks the background part and draws the answer. Titles and companies are outside text: textContent only.
const WORDS = new Map([
  ["not-connected", "Not connected yet: press Connect and paste the connect code from Settings → Browser plugin."],
  ["no-dashboard", "Can't reach the dashboard: start it. If it runs on another computer, check that it is awake and that Tailscale is on; if it still can't, press Connect again."],
  ["not-logged-in", "Open any page of the dashboard (log in if it asks), then press Fill again. The plugin only works while the dashboard was used in the last 5 minutes."],
  ["no-key", "This browser's key no longer works: make a new connect code in Settings → Browser plugin."],
  ["wrong-plugin", "The key belongs to another plugin: remove this browser in Settings → Browser plugin and add it again."],
  ["old-plugin", "This plugin is too old for the dashboard: update it."],
  ["no-job", "This page isn't the form of one of your jobs."],
  ["no-form", "This tab isn't a job's form."],
  ["not-ready", "This job can't be filled yet: answer its open decisions, or see why on its page."],
  ["no-ticket", "No fill was waiting for this tab. If you pressed Open and fill, the job's page in the dashboard says why (the pause, today's limit, or a step still open), or the fill went to another tab or browser. Once that is cleared, press Open and fill again."],
  ["reload", "Reload this tab: the fill starts by itself."],
  ["ended", "The fill ended before it finished: check this tab, and fill in the rest yourself."],
  ["moved", "This page has moved since it loaded, so the plugin won't fill it. Reload the tab and check its address."],
  ["reloaded", "This tab was reloaded, so the form may be empty: a reload doesn't fill again. Press Fill to start over."],
  ["filling", "Filling this tab…"],
  ["reading", "Reading this form…"],
  ["read", "The form was read. Go back to the job's box and reload it."],
  ["too-few", "This read found too few of the form's questions, so the saved form stays. Check the tab, then press Read again."],
  ["known", ""],
  ["honest", "Filling shares these answers and your PDF with the site, even before you press Submit. Other plugins in this browser can read them too."],
  ["app-error", "Something went wrong. Try again."],
  ["unexpected-page", "This page didn't look like the job's form, so the fill stopped: check the tab."],
  ["nothing-to-fill", "None of your answers could go on this form."],
  ["bot-check", "The site wants to check you are a person. Finish it in the open tab, then fill in the rest yourself: the plugin stops wherever this check shows."],
  ["limit", "The site says you've reached its limit on applications."],
  ["cant-set", "The form wouldn't let the plugin set any box: fill it in yourself."],
  ["looks-sent", "You pressed Submit here: say what happened in the job's box."],
  ["unsaved", "The latest read of this form couldn't be saved."],
  ["recorded", "The site showed its thank-you page after your press of Submit, so this was recorded."],
]);

// The answers that connecting again puts right: the Connect button shows with each
const RECONNECT = new Set(["not-connected", "no-dashboard", "no-key", "wrong-plugin"]);

const part = (id) => document.getElementById(id);

function show(id, text) {
  part(id).textContent = text;
  part(id).hidden = false;
}

const words = (kind) => WORDS.get(kind) ?? WORDS.get("app-error");
const counted = (said) => `Filled ${said.filled}, left ${said.left} for you.`;

function howItWent(said) {
  if (said.state === "filled") return `${counted(said)} Check the form before you press Submit yourself.`;
  if (said.state === "stopped") return `${words(said.kind)} ${counted(said)}`;
  return said.problem ? words(said.problem) : "";
}

function saidWords(said) {
  const later = [said.recorded ? words("recorded") : said.looks && words("looks-sent"), said.unsaved && words("unsaved")];
  return [howItWent(said), ...later].filter(Boolean).join(" ");
}

// What the app kept out, or the plugin left, in the app's own words: each line is text, never markup.
function drawList(list, heading, found, title) {
  const items = (found?.shown ?? []).map((line) => {
    const item = document.createElement("li");
    item.textContent = `${line.question}: ${line.what}`;
    return item;
  });
  part(list).replaceChildren(...items);
  part(list).hidden = items.length === 0;
  part(heading).textContent = `${title}: ${found?.count ?? 0}`;
  part(heading).hidden = items.length === 0;
}

function draw(answer) {
  part("say").textContent = words(answer?.say);
  part("fill").hidden = answer?.say !== "known";
  part("honest").hidden = answer?.say !== "known";
  part("connect").hidden = !RECONNECT.has(answer?.say);
  part("job").hidden = !answer?.link;
  if (answer?.link) part("job").href = answer.link;
  if (answer?.title !== undefined) {
    show("title", answer.title);
    show("company", answer.company);
  }
  if (answer?.say === "known") show("honest", words("honest"));
  const said = answer?.said && answer.said.problem !== answer.say ? saidWords(answer.said) : "";
  part("said").textContent = said;
  part("said").hidden = !said;
  drawList("unsent", "unsentsay", said ? answer.said.unsent : undefined, "Not sent");
  drawList("leftwhy", "leftsay", said ? answer.said.leftWhy : undefined, "Left for you");
}

part("fill").addEventListener("click", async () => {
  part("fill").disabled = true;
  draw(await chrome.runtime.sendMessage({ do: "fill" }));
  part("fill").disabled = false;
});
part("connect").addEventListener("click", () => chrome.runtime.openOptionsPage());

chrome.runtime.sendMessage({ do: "status" }).then(draw);
