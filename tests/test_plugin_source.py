"""The plugin's own files, read as text: the manifest's rules, what no file may hold and what only one may. These guard
against a slip, not a determined change. Comments are taken out first, so a word in one hides and fails nothing."""

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.config import PHONE_ADDRESS
from app.resume import CONTROL
from app.sources import closed_site
from app.submit import ashby, fill_words, greenhouse, lever
from app.web import plugin, security

PLUGIN = Path(__file__).parents[1] / "plugin"
FAKE_CODE = "fake-connect-code_" + "x" * 25  # 43 characters, as long as a real one
BACKGROUND, PAGE, WATCH, POPUP, OPTIONS = "background.js", "page.js", "watch.js", "popup.js", "options.js"
DROPDOWN = "dropdown.js"
HOSTS = {
    "https://job-boards.greenhouse.io/*",
    "https://jobs.lever.co/*",
    "https://jobs.ashbyhq.com/*",
    "http://127.0.0.1:8765/*",
}
FORM_PAGES = {
    "greenhouse": (greenhouse.FORM_PAGE, "https://job-boards.greenhouse.io/embed/job_app*"),
    "lever": (lever.FORM_PAGE, "https://jobs.lever.co/*/apply*"),
    "ashby": (ashby.FORM_PAGE, "https://jobs.ashbyhq.com/*/application*"),
}
BANNED_PERMISSIONS = {
    "<all_urls>", "activeTab", "tabs", "debugger", "webRequest", "cookies", "history", "downloads", "scripting",
    "nativeMessaging", "management",
}  # fmt: skip
BANNED_KEYS = {"web_accessible_resources", "externally_connectable", "key", "optional_permissions"}
ELSEWHERE_HOSTS = ["https://*.ts.net/*"]  # asked for one address at a time, on the options page's press
BANNED_WORDS = (
    ".submit(", "requestSubmit", "KeyboardEvent", "keydown", "keypress", "keyup", "eval(", "new Function",
    "execCommand", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "console.", "executeScript",
    "postMessage", 'addEventListener("message"', "importScripts", "import(", 'createElement("script")', "dropEffect",
    "DragEvent",
)  # fmt: skip
ONLY_IN_BACKGROUND = ("fetch(", "chrome.storage", "/plugin/", "Authorization")
NEVER_ON_THE_PAGE = ("XMLHttpRequest", "WebSocket", "sendBeacon")
HONEST = (
    "Filling shares these answers and your PDF with the site, even before you press Submit. Other plugins in this "
    "browser can read them too."
)
# Each is the whole rule in one line, so a slip that keeps the rule's words elsewhere still shows here
LINES_THAT_HOLD_A_RULE = (
    (BACKGROUND, "if (record?.ticket && here && record.answered) {"),
    (BACKGROUND, "base && JOB_PAGE.test(answer.body.job) ? `${base}${answer.body.job}` : undefined"),
    (PAGE, "const why = await setLine(line, boxes(root).get(line.key), root);"),
    (PAGE, 'if (!box.matches(TEXT_BOX)) return "cant-set";'),
    (POPUP, "item.textContent = `${line.question}: ${line.what}`;"),
    (PAGE, "const LATE_PASSES = 2;"),
    (
        PAGE,
        'if (box.matches(DROPDOWN)) return ((shownPick(box, root) ?? "") || box.value).trim() !== "";',
    ),
    (PAGE, 'if (touched.has(line.key) || line.kind === "file") continue;'),
    (PAGE, 'else if (holds(list, root)) left.push({ key: line.key, why: "has-text" });'),
    (BACKGROUND, "if (!record?.ticket || !record.answered || !Array.isArray(message.fields)) return {};"),
    (
        BACKGROUND,
        "const said = { state, kind, filled, left: unfilled.size, unsent: record.unsent, leftWhy: notSent(answer.body.left) };",  # noqa: E501
    ),
    (PAGE, """if (line.kind === "consent") return box.matches('input[type="checkbox"]') ? tick(box) : "cant-set";"""),
)
ON_THE_FORM = 'if (!(await onForm(tabId, record))) return { stop: "report" };'
ELSEWHERE = (
    "No fill was waiting for this tab. If you pressed Open and fill, the job's page in the dashboard says why (the "
    "pause, today's limit, or a step still open), or the fill went to another tab or browser. Once that is cleared, "
    "press Open and fill again."
)
# A string first, so that // in an address isn't taken for a comment
STRING_OR_COMMENT = re.compile(
    r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)|//[^\n]*|/\*.*?\*/""", re.S
)


def without_comments(text):
    return STRING_OR_COMMENT.sub(lambda found: found[1] or "", text)


def code(name):
    """A file's text, without its comments if it's JavaScript."""
    text = (PLUGIN / name).read_text("utf-8")
    return without_comments(text) if name.endswith(".js") else text


def files(*patterns):
    return sorted(str(path.relative_to(PLUGIN)) for pattern in patterns for path in PLUGIN.rglob(pattern))


def page_side():
    """Whatever runs on a job's page: page.js, watch.js and the boards, once they exist."""
    return [name for name in files("*.js") if name not in (BACKGROUND, POPUP, OPTIONS)]


def function(name):
    """One function of background.js."""
    found = re.search(rf"^(?:async )?function {name}\(.*?^}}$", code(BACKGROUND), re.S | re.M)
    assert found, name
    return found[0]


def handlers(name):
    """The names a background.js `Map` answers to, and the function each runs."""
    found = re.search(rf"^const {name} = new Map\(\[(.*?)\]\);$", code(BACKGROUND), re.S | re.M)
    assert found, name
    return dict(re.findall(r'\["(\w+)", (\w+)\]', found[1]))


@pytest.fixture
def manifest():
    return json.loads((PLUGIN / "manifest.json").read_text("utf-8"))


def test_comments_are_taken_out_and_strings_stay():
    text = 'const a = "http://x"; // eval(\n/* console.\n*/ const b = `//${a}`;'
    assert without_comments(text) == 'const a = "http://x"; \n const b = `//${a}`;'


# The manifest


def test_the_manifest_s_frame(manifest):
    assert (manifest["manifest_version"], manifest["version"]) == (3, "0.5.0")
    assert manifest["minimum_chrome_version"] == "120"
    assert manifest["background"] == {"service_worker": "background.js"}
    assert manifest["action"]["default_popup"] == "popup.html"
    assert manifest["options_ui"] == {"page": "options.html", "open_in_tab": True}


def test_the_plugin_asks_only_for_storage(manifest):
    assert manifest["permissions"] == ["storage"]
    assert not BANNED_PERMISSIONS & set(manifest["permissions"] + manifest["host_permissions"])


def test_the_hosts_are_exactly_these(manifest):
    assert len(manifest["host_permissions"]) == len(HOSTS) and set(manifest["host_permissions"]) == HOSTS


def test_another_computer_is_only_ever_asked_for_one_address_at_a_time(manifest):
    assert manifest["optional_host_permissions"] == ELSEWHERE_HOSTS  # granted by Chrome's own question, not at install
    assert [host for host in manifest["host_permissions"] if "ts.net" in host] == []
    asks = [name for name in files("*.js") if "permissions.request" in code(name)]
    assert asks == [OPTIONS] and code(OPTIONS).count("permissions.request(") == 1
    press = code(OPTIONS).partition("async function connect() {")[2]
    assert (
        press.index("elsewhere(")
        < press.index("`Connecting to ${place}…")
        < press.index("permissions.request({ origins: [`${place}/*`] })")
        < press.index('ask({ do: "pair", key: pasted, place, here: yes }, true)')
    )  # the one cleaned address, asked for on the press, before the key goes anywhere
    click = code(OPTIONS).partition('part("connect").addEventListener("click", async () => {')[2]
    assert (
        click.index('part("connect").disabled = true;')
        < click.index("await connect();")
        < click.index('part("connect").disabled = false;')
    )  # one press at a time, the button back whatever happens
    assert click.partition("await connect();")[0].count("await") == 0  # the press reaches Chrome's question first


def test_the_box_keeps_the_code_until_it_is_kept_or_is_no_code():
    press = code(OPTIONS).partition("async function connect() {")[2]
    refused, _, sent = press.partition("permissions.request(")
    assert refused.count('key.value = ""') == 1 and 'WORDS.get(pasted ? "bad-place" : "bad-key")' in refused
    assert sent.count('key.value = ""') == 1 and 'if (answer?.say === "paired") key.value = "";' in sent


def read_code(pasted):
    """(key, place) as `connect` in options.js reads a connect code, place "" for this computer; None if refused."""
    pattern = re.search(r"^const CODE = /\^(.*)\$/;$", code(OPTIONS), re.M)[1]
    found = re.search(rf"\A{pattern}\Z", pasted)
    if not found:
        return None
    place = elsewhere(found[1]) if found[1] is not None else ""
    return None if found[1] is not None and not place else (found[2], place)


@pytest.mark.parametrize(
    ("pasted", "read"),
    [
        (FAKE_CODE, (FAKE_CODE, "")),  # a key alone: this computer, as before
        (f"https://laptop.tail0000.ts.net#{FAKE_CODE}", (FAKE_CODE, "https://laptop.tail0000.ts.net")),
        (f"HTTPS://Laptop.tail0000.ts.net:8443/#{FAKE_CODE}", (FAKE_CODE, "https://laptop.tail0000.ts.net:8443")),
        (f"#{FAKE_CODE}", None),  # no address, but not a key alone either
        (f"https://example.com#{FAKE_CODE}", None),
        (f"http://127.0.0.1:8765#{FAKE_CODE}", None),
        (f"https://laptop.tail0000.ts.net/jobs#{FAKE_CODE}", None),
        (f"https://laptop.tail0000.ts.net#x#{FAKE_CODE}", None),
        (f"https://laptop.tail0000.ts.net {FAKE_CODE}", None),
        ("https://laptop.tail0000.ts.net", None),
        ("https://laptop.tail0000.ts.net#", None),
        (FAKE_CODE[:31], None),
        ("x" * 129, None),
        ("", None),
    ],
)
def test_a_code_is_a_key_alone_or_a_good_address_and_a_key(pasted, read):
    assert read_code(pasted) == read


def test_the_code_is_read_by_the_key_s_one_shape_and_the_one_address_rule():
    shape = re.search(r"^const KEY_SHAPE = /\^(.*)\$/;$", code(BACKGROUND), re.M)[1]
    assert rf"const CODE = /^(?:([^#]*)#)?({shape})$/;" in code(OPTIONS)
    press = code(OPTIONS).partition("async function connect() {")[2]
    assert "const [, named, pasted] = CODE.exec(key.value.trim()) ?? [];" in press
    assert "const far = named !== undefined;" in press and 'const place = far ? elsewhere(named) : "";' in press
    assert press.index("if (!pasted || (far && !place)) {") < press.index("return;") < press.index("await")


def test_a_key_alone_never_moves_a_plugin_off_another_computer_without_a_second_press():
    pair = function("pair")
    stop = 'if (base === HERE && before && here !== true) return { say: "kept-elsewhere" };'
    assert pair.index('storage.local.get("place")') < pair.index(stop) < pair.index("await proves(base, key)")
    assert pair.index(stop) < pair.index('send(base, "hello"')  # before the key goes anywhere
    options = code(OPTIONS)
    # a yes is only for the same key, right after that answer; Connect is still off for a double click
    press = options.partition("async function connect() {")[2]
    assert options.count("told = ") == 3 and 'let told = "";' in options
    used_up = press.index('told = "";')  # by any press, also one that ends early
    assert press.index("const yes = told === pasted;") < used_up < press.index("return;")
    assert 'told = answer?.say === "kept-elsewhere" ? pasted : "";' in press
    assert "if (told) await new Promise((done) => setTimeout(done, 1500));" in press
    assert options.index('part("connect").disabled = true;') < options.index("await connect();")
    said = re.search(r'\["kept-elsewhere", "(.*)"\]', options)[1]
    assert said.startswith("Nothing was sent.") and "press Connect again" in said


def test_the_check_is_said_right_after_a_connect_and_says_how_to_put_it_right():
    options = code(OPTIONS)
    assert "if (pressed && place) line.textContent += ` ${CHECK}`;" in options
    assert 'ask({ do: "paired" });' in options
    check = re.search(r'^const CHECK = "(.*)";$', options, re.M)[1]
    assert "as connected today, with this plugin's ID" in check and "make a new code there" in check
    assert "remove the old entry" in check and "just now" not in options


def test_nothing_is_open_to_pages_or_other_plugins_and_no_id_is_fixed(manifest):
    assert not BANNED_KEYS & set(manifest)


def test_the_page_part_runs_only_on_form_pages_in_the_top_frame(manifest):
    scripts = manifest["content_scripts"]
    assert [script["matches"] for script in scripts] == [[pattern] for _, pattern in FORM_PAGES.values()]
    assert [script["js"] for script in scripts] == [[f"boards/{site}.js", WATCH, DROPDOWN, PAGE] for site in FORM_PAGES]
    for script in scripts:
        assert set(script) == {"matches", "js", "run_at"} and script["run_at"] == "document_idle"


@pytest.mark.parametrize(("site", "form_page", "pattern"), [(site, *found) for site, found in FORM_PAGES.items()])
def test_each_form_page_is_open_to_the_app_and_reached_by_the_plugin(manifest, site, form_page, pattern):
    address = form_page.format("acme", "123")
    parts = urlsplit(address)
    assert not closed_site(address)
    assert f"{parts.scheme}://{parts.hostname}/*" in manifest["host_permissions"]
    assert fnmatchcase(address, pattern)


# What no file may hold


@pytest.mark.parametrize("word", BANNED_WORDS)
def test_no_file_holds_a_banned_word(word):
    assert [name for name in files("*.js", "*.html") if word in code(name)] == []


@pytest.mark.parametrize("word", ONLY_IN_BACKGROUND)
def test_only_the_background_part_holds(word):
    assert word in code(BACKGROUND)
    assert [name for name in files("*.js", "*.html") if name != BACKGROUND and word in code(name)] == []


@pytest.mark.parametrize("word", NEVER_ON_THE_PAGE)
def test_the_page_side_makes_no_network_call(word):
    assert [name for name in page_side() if word in code(name)] == []


def test_the_only_events_made_are_input_and_change_and_a_press_on_an_option():
    for name in files("*.js"):
        press = (("MouseEvent", '"mousedown"'), ("MouseEvent", '"click"'))
        allowed = press if name == DROPDOWN else (("Event", '"input"'), ("Event", '"change"'))
        for event, first in re.findall(r"new\s+(\w*Event)\(\s*([^,)\s]*)", code(name)):
            assert (event, first) in allowed, name


def test_a_click_is_made_once_and_never_finds_a_button():
    clicks = [name for name in files("*.js") for _ in re.findall(r"\.click\(", code(name))]
    assert clicks == ([PAGE] if (PLUGIN / PAGE).exists() else [])
    finds = re.compile(r"""(?:querySelector(?:All)?|closest|matches)\(\s*["'`][^"'`]*\bbutton\b""")
    assert [name for name in page_side() if finds.search(code(name))] == []


def test_no_page_has_inline_scripts_or_styles():
    for name in files("*.html"):
        page = code(name)
        assert re.findall(r"<script(?![^>]*\bsrc=)", page) == [] and "<style" not in page, name
        assert re.findall(r"""\s(?:on\w+|style)=["']""", page) == [], name


# The background part


def test_the_dashboard_s_address_is_written_once():
    lines = [line for line in code(BACKGROUND).splitlines() if "127.0.0.1" in line]
    assert lines == ['const HERE = "http://127.0.0.1:8765";']
    assert [name for name in files("*.js", "*.html") if name != BACKGROUND and "127.0.0.1" in code(name)] == []


def rule(name):
    """The address rule as written in one file: its two patterns and its function."""
    text = code(name)
    patterns = re.findall(r"^const (?:PRINTABLE|TAILNET) = .*;$", text, re.M)
    return patterns, re.search(r"^function elsewhere\(typed\) \{.*?^}$", text, re.S | re.M)[0]


def elsewhere(typed):
    """The plugin's rule, step for step as `elsewhere` in background.js does it (its text is pinned below)."""
    patterns = dict(re.findall(r"^const (PRINTABLE|TAILNET) = /\^(.*)\$/;$", code(BACKGROUND), re.M))
    # JavaScript's ^…$ without flags is the whole text; Python's $ would also take a last newline: \A…\Z
    bodies = [patterns[name].replace("\\/", "/") for name in ("PRINTABLE", "TAILNET")]
    printable, tailnet = (re.compile(rf"\A{body}\Z") for body in bodies)
    if not isinstance(typed, str) or not printable.search(typed):
        return ""
    cleaned = re.sub("/$", "", typed.lower())
    found = tailnet.search(cleaned)
    if not found or (found[1] and (found[1] == "443" or int(found[1]) > 65535)):
        return ""
    return cleaned


def test_the_address_rule_is_one_rule_in_both_parts():
    assert rule(BACKGROUND) == rule(OPTIONS) and len(rule(BACKGROUND)[0]) == 2
    assert rule(BACKGROUND)[1] == (
        "function elsewhere(typed) {\n"
        '  if (typeof typed !== "string" || !PRINTABLE.test(typed)) return "";\n'
        '  const cleaned = typed.toLowerCase().replace(/\\/$/, "");\n'
        "  const found = TAILNET.exec(cleaned);\n"
        '  if (!found || (found[1] && (found[1] === "443" || Number(found[1]) > 65535))) return "";\n'
        "  return cleaned;\n"
        "}"
    )


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("https://laptop.tail0000.ts.net", "https://laptop.tail0000.ts.net"),
        ("HTTPS://Laptop.Tail0000.TS.net/", "https://laptop.tail0000.ts.net"),  # pasted from the address bar
        ("https://laptop.tail0000.ts.net:8443", "https://laptop.tail0000.ts.net:8443"),
        ("https://my-pc.tail0000.ts.net:65535", "https://my-pc.tail0000.ts.net:65535"),
        ("http://laptop.tail0000.ts.net", ""),  # not https
        ("https://laptop.ts.net", ""),  # no tailnet name
        ("https://laptop.tail0000.ts.net.example.com", ""),  # another domain
        ("https://laptop.tail0000.ts.net/jobs", ""),  # a path
        ("https://laptop.tail0000.ts.net//", ""),
        ("https://laptop.tail0000.ts.net?x=1", ""),  # a query
        ("https://laptop.tail0000.ts.net#top", ""),  # a fragment
        ("https://me:pw@laptop.tail0000.ts.net", ""),  # user:password
        ("https://laptop.tail0000.ts.net:443", ""),  # the default port written out: the dashboard refuses it too
        ("https://laptop.tail0000.ts.net:65536", ""),  # no such port
        ("https://laptop.tail0000.ts.net:0", ""),
        ("https://lapto\u212a.tail0000.ts.net", ""),  # a look-alike letter (Kelvin sign) that lower() makes a "k"
        ("https://lapt\u043ep.tail0000.ts.net", ""),  # a Cyrillic letter that looks like "o"
        ("https://xn--laptp-6ve.tail0000.ts.net", "https://xn--laptp-6ve.tail0000.ts.net"),  # plain ASCII as typed
        ("https://laptop.tail0000.ts.net ", ""),  # a space (the page trims the box first)
        ("https://laptop.tail0000.ts.net\n", ""),  # a last newline: JavaScript's $ refuses it, so must the copy
        ("https://laptop.tail0000.ts.net\t", ""),
        ("https://laptop.tail0000.ts.net.", ""),  # a trailing dot
        ("https://tail0000.ts.net", ""),  # one label: no computer name
        ("https://laptop.tail0000.ts.net:0443", ""),  # a port with a leading 0
        ("https://laptop.tail0000.ts.net:00", ""),
        ("https://laptop.tail0000.ts.net:8443@example.com", ""),  # userinfo that hides another host
        ("https://laptop.tail0000.ts.net\\", ""),  # a backslash
        ("https://laptop%2etail0000.ts.net", ""),  # an escaped dot
        ("https://127.0.0.1:8765", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_only_an_https_tailscale_address_is_kept(typed, kept):
    assert elsewhere(typed) == kept
    if kept:  # at least as strict as the dashboard's own phone address rule
        assert PHONE_ADDRESS.fullmatch(kept) and not kept.endswith(":443")


def test_the_key_goes_only_where_it_was_kept_for():
    assert code(BACKGROUND).count("fetch(") == 1 and "fetch(`${base}/plugin/${route}`" in function("send")
    sends = re.findall(r"(?<!function )\bsend\(([^)]*)\)", code(BACKGROUND))
    assert sends == [
        'base, "proof", { kid, nonce }, ""',  # proves: no key
        "base, route, body, key",  # call
        'base, "hello", { version: MANIFEST.version }, key',  # pair, once another computer has proved itself
    ]
    assert "...(key ? { Authorization: `Bearer ${key}` } : {})" in function("send")  # no key, no Authorization
    read = 'const { key, place, proven } = await chrome.storage.local.get(["key", "place", "proven"]);'
    assert read in function("pairing")
    assert "const base = place ? elsewhere(place) : HERE;" in function("pairing")  # checked again at each read
    assert "return key ? send(base, route, body, key) : NOT_PAIRED;" in function("call")
    assert re.findall(r"\bcall\([^)]*\bkey\)", code(BACKGROUND)) == []  # no caller hands a key of its own
    # a kept pair that fails the rule sends nothing: it never falls back to this computer with the key
    pairing = function("pairing")
    assert 'const made = base === HERE ? "" : await seal(key, base);' in pairing
    assert 'const outcome = base === HERE || proven === made ? "proved" : await proves(base, key);' in pairing
    assert "const seal = async (key, base) => `${await kidOf(await sha256(key))}@${base}`;" in code(BACKGROUND)
    assert '  return outcome === "proved" ? { key, base } : {};' in pairing  # a key only for this computer or a proof
    assert 'if (outcome === "unreachable") return { base, unreachable: true };' in pairing  # no key in it
    assert "if (unreachable) return NO_DASHBOARD;" in function("call")
    # one reading of the pair: every handler that asks "is there a key?" asks pairing()
    assert "storedKey" not in code(BACKGROUND)
    assert [name for name in ("open", "status", "fill", "paired") if "await pairing();" not in function(name)] == []


def test_the_proof_is_made_the_dashboard_s_way_and_compared_whole():
    proves = function("proves")
    assert f'const PROOF_LABEL = "{plugin.PROOF_LABEL}";' in code(BACKGROUND)
    assert "const kidOf = async (stored) => (await sha256(`${PROOF_LABEL}|id|${stored}`)).slice(0, 16);" in code(
        BACKGROUND
    )
    assert "const stored = await sha256(key);" in proves and "const kid = await kidOf(stored);" in proves
    # keyed by the key's hash, as the dashboard keys it
    assert 'importKey("raw", text.encode(stored), { name: "HMAC", hash: "SHA-256" }, false, ["sign"])' in proves
    assert 'if (answer.status === 0) return "unreachable";' in proves
    # a 200 with null or no object is refused, not a throw
    assert "const sent = answer.status === 200 ? answer.body?.proof : undefined;" in proves
    assert 'if (typeof sent !== "string" || sent.length !== 64) return "refused";' in proves
    assert 'return differ === 0 ? "proved" : "refused";' in proves
    assert "text.encode(`${PROOF_LABEL}|${nonce}|${new URL(base).host}`)" in proves  # the host this plugin dialed
    assert "crypto.getRandomValues(new Uint8Array(32))" in proves
    assert "for (let at = 0; at < 64; at += 1) differ |= wanted.charCodeAt(at) ^ sent.charCodeAt(at);" in proves
    assert "key" not in proves.partition('send(base, "proof"')[2].partition(";")[0].replace('""', "")


def test_every_call_has_a_time_limit_that_reads_as_not_reached(manifest):
    assert 'signal: AbortSignal.timeout(route === "file" ? FILE_LIMIT_MS : LIMIT_MS),' in function("send")
    limits = dict(re.findall(r"^const (LIMIT_MS|FILE_LIMIT_MS) = ([0-9_]+);$", code(BACKGROUND), re.M))
    assert limits == {"LIMIT_MS": "15_000", "FILE_LIMIT_MS": "25_000"}  # under Chrome's 30 s for a worker's fetch
    assert "return NO_DASHBOARD;" in function("send").partition("catch {")[2]  # a call cut off is "can't reach"
    assert int(manifest["minimum_chrome_version"]) >= 103  # AbortSignal.timeout is in Chrome from 103


def test_a_broken_pair_reads_as_broken_on_the_connect_page():
    paired = function("paired")
    assert paired.index("await pairing();") < paired.index('say: "paired"')
    assert '"broken" : "not-connected"' in paired and '["broken", "The kept address can\'t be used' in code(OPTIONS)
    assert 'if (unreachable) return { say: "unreached" };' in paired and '["unreached", "A key is kept' in code(OPTIONS)
    assert "If the dashboard there is older than this plugin, update it" in code(OPTIONS)


def test_form_addresses_come_from_the_manifest_alone():
    assert "MANIFEST = chrome.runtime.getManifest()" in code(BACKGROUND) and "MANIFEST.content_scripts" in code(
        BACKGROUND
    )
    assert [site for site in ("greenhouse", "lever", "ashbyhq") if site in code(BACKGROUND)] == []


def test_each_call_sends_no_cookie_follows_no_redirect_and_keeps_no_copy():
    send = function("send")
    assert 'credentials: "omit"' in send and 'redirect: "error"' in send and 'cache: "no-store"' in send
    assert "protocol: PROTOCOL" in send and code(BACKGROUND).count("fetch(") == 1


def test_the_two_sides_speak_the_same_protocol():
    assert f"const PROTOCOL = {plugin.PROTOCOL};" in code(BACKGROUND)


def test_a_failed_call_keeps_no_error_text():
    assert "catch {" in function("send") and "catch (" not in code(BACKGROUND)


def test_each_part_has_its_own_map_of_handlers():
    assert handlers("PAGE") == {
        "open": "open", "form": "form", "more": "more", "file": "file", "done": "done", "moved": "moved",
        "watch": "watch", "read": "read",
    }  # fmt: skip
    assert handlers("POPUP") == {"status": "status", "fill": "fill"}
    assert handlers("OPTIONS") == {"pair": "pair", "paired": "paired"}


def test_a_message_is_checked_for_who_sent_it_before_any_handler():
    gate = function("handlerFor")
    assert gate.index("sender.id !== chrome.runtime.id") < gate.index("POPUP.get")
    assert "sender.url === POPUP_PAGE" in gate and "sender.url === OPTIONS_PAGE" in gate
    assert "sender.frameId === 0 && sender.tab?.url && FORM_ORIGINS.has(sender.origin)" in gate
    assert code(BACKGROUND).count("onMessage.addListener") == 1


def test_the_connect_page_opens_by_itself_only_when_first_loaded():
    installed = code(BACKGROUND).partition("chrome.runtime.onInstalled.addListener(({ reason }) => {")[2]
    assert 'if (reason === "install") chrome.runtime.openOptionsPage();' in installed
    assert 'call("hello", { version: MANIFEST.version });' in installed  # after an update, the new version is told
    assert code(BACKGROUND).count("openOptionsPage(") == 1


def test_the_first_status_never_wipes_what_a_press_said():
    options = code("options.js")
    assert re.search(r"^let used = false;", options, re.M)
    listener = options.partition('part("connect").addEventListener("click", async () => {')[2]
    assert listener.lstrip().startswith("used = true;")
    assert "if (pressed || !used) draw(answer, pressed);" in options


def test_the_popup_offers_connect_wherever_connecting_again_helps():
    popup = code("popup.js")
    assert 'const RECONNECT = new Set(["not-connected", "no-dashboard", "no-key", "wrong-plugin"]);' in popup
    assert 'part("connect").hidden = !RECONNECT.has(answer?.say);' in popup


def test_no_other_plugin_or_page_can_reach_the_background_part():
    assert "External" not in code(BACKGROUND)


def test_no_address_ever_comes_from_a_message():
    assert re.findall(r"\bmessage\.(?:address|url|origin|tab|place)\b", code(BACKGROUND)) == []
    # the one place in a message: the options page's choice, read only by `pair`, and only through the rule
    assert [name for name in re.findall(r"^(?:async )?function (\w+)\(", code(BACKGROUND), re.M)
            if "place } = message" in function(name)] == ["pair"]  # fmt: skip
    assert 'const base = place === "" ? HERE : elsewhere(place);' in function("pair")
    assert "address = sender.tab.url" in function("open")
    assert "address: tab.url" in function("fill") and "address: tab.url" in function("status")
    assert "chrome.tabs.query" in function("activeTab")


def test_only_the_popup_s_press_reaches_the_fill_route():
    calling = re.findall(r'^(?:async )?function (\w+)\((?:(?!^}$).)*?call\("fill"', code(BACKGROUND), re.S | re.M)
    assert calling == ["fill"] and "fill" not in {*handlers("PAGE"), *handlers("OPTIONS")}


def test_the_tab_s_address_is_checked_again_before_the_form_and_a_pdf():
    assert "chrome.tabs.get(tabId)" in function("onForm") and "  return tab.url === record.address;\n" in function(
        "onForm"
    )
    for name, route in (("form", 'call("form"'), ("file", 'call("file"')):
        assert function(name).index(ON_THE_FORM) < function(name).index(route)


def test_a_slot_is_one_the_pack_named():
    assert "!record.slots.includes(message.slot)" in function("file")


def test_a_form_the_app_can_t_read_stays_for_the_page_part_to_report():
    form = function("form")
    refused = form.index("answer.status === 400 || answer.status === 413")
    assert form.index('{ stop: "report" }', refused) < form.index("const problem = answer.status === 200")
    assert 'stop: "moved"' not in code(BACKGROUND)


STOP = 'if (outcome !== "proved") return { say: outcome === "unreachable" ? "no-dashboard" : "not-proven" };'


def test_storage_is_locked_before_the_key_is_saved():
    pair = function("pair")
    assert (
        pair.index("KEY_SHAPE")
        < pair.index("elsewhere(place)")
        < pair.index("permissions.contains(")
        < pair.index("setAccessLevel")
        < pair.index("if (base !== HERE) {\n    const outcome = await proves(base, key);")
        < pair.index(STOP)
        < pair.index('send(base, "hello"')
        < pair.index("const made = await seal(key, base);")
        < pair.index("storage.local.set({ key, place: kept, proven: made })")
        < pair.index("const old = elsewhere(before);")
        < pair.index("permissions.remove({ origins: [`${old}/*`] })")
        < pair.index("if (before !== kept) await chrome.storage.session.clear().catch(() => {});")
    )  # the old place's permission (checked by the rule first) and the tabs' records go only once the new pair is kept
    assert "${before}" not in pair
    assert re.findall(r"storage\.local\.set\(([^)]*)\)", code(BACKGROUND)) == [
        "{ proven: made }",  # pairing: a pair without its seal, once it has proved itself; never a key
        "{ key, place: kept, proven: made }",  # pair: the only place a key is kept
    ]
    assert "now.proven !== made" in pair
    assert code(BACKGROUND).count("setAccessLevel(TRUSTED)") == 2  # and again at each start


def test_no_reply_holds_the_ticket_or_the_key():
    replies = [re.sub(r'"[^"]*"', "", reply) for reply in re.findall(r"return \{[^\n]*", code(BACKGROUND))]
    assert replies and [reply for reply in replies if re.search(r"\b(?:ticket|key)\b", reply)] == []


# The page part


def page_function(name, file=PAGE):
    found = re.search(rf"^(?:async )?function {name}\(.*?^}}$", code(file), re.S | re.M)
    assert found, name
    return found[0]


@pytest.mark.parametrize("name", [PAGE, WATCH, DROPDOWN, *(f"boards/{site}.js" for site in FORM_PAGES)])
def test_the_page_part_s_files_exist(name):
    assert (PLUGIN / name).is_file()


@pytest.mark.parametrize("site", FORM_PAGES)
def test_a_board_is_one_constant_with_an_anchor(site):
    assert code(f"boards/{site}.js").startswith("const BOARD = {") and "anchor:" in code(f"boards/{site}.js")


def test_exactly_one_choice_is_picked_by_its_whole_words():
    only = page_function("only")
    assert "tidy(textOf(item)) === wanted" in only and "return found.length === 1 ? found[0] : undefined;" in only


def test_a_stop_is_looked_for_before_each_line_and_after_the_last():
    stop_here = page_function("stopHere")
    assert 'if (location.href !== address || !root.isConnected) return "unexpected-page";' in stop_here
    assert 'return botCheck() ? "bot-check" : undefined;' in stop_here
    fill = page_function("fillLines")
    loop = fill[fill.index("for (const [at, line]") : fill.index("await quiet();")]
    assert loop.index("const stop = stopHere(address, root);") < loop.index("await setOne(line, root)")
    assert "if (stop) return stopAt(stop, lines.slice(at), done, left, root);" in loop
    after = fill[fill.index("await quiet();") :]
    assert after.index("const late = stopHere(address, root);") < after.index("readBack(done, left, root)")
    assert "if (late) return stopAt(late, [], done, left, root);" in after


def test_a_line_counts_as_set_only_if_it_reads_back():
    body = page_function("readBack")
    assert "if (list && (named || same(name ?? line.value, value))) stuck += 1;" in body
    assert 'named = list && line.kind === "file" && !value && name && textAround(list[0], root).includes(name);' in body


def test_a_file_box_outside_the_form_counts_only_outside_every_form_and_only_when_its_name_is_used_once():
    body = page_function("boxes")
    assert '!root.contains(box) && !box.closest("form") && !found.has(key) && usedOnce(key)' in body
    assert 'querySelectorAll(`[name="${CSS.escape(key)}"], [id="${CSS.escape(key)}"]`).length === 1' in code(PAGE)


def test_several_picks_never_go_on_a_drop_down_of_one_pick():
    first = page_function("setOptions").splitlines()[1].strip()
    assert first == 'if (labels.length > 1 && !box.multiple) return "no-choice";'


def test_only_a_group_of_choices_may_share_a_key():
    assert re.search(r"^const isGroup = .*\.every\(\(box\) => box\.matches\(TICK_BOX\)\);$", code(PAGE), re.M)
    assert 'if (!list || (list.length > 1 && !isGroup(line, list))) return "no-box";' in page_function("setLine")
    assert (
        'if (list?.length !== 1 || !list[0].matches(\'input[type="file"]\')) return { why: "no-box" };'
        in page_function("upload")
    )


def test_the_form_is_found_once_and_only_a_formless_board_reads_the_whole_page():
    assert code(PAGE).count("querySelector(BOARD.anchor)") == 1
    assert 'anchor?.closest("form") ?? (anchor && BOARD.formless ? document.body : undefined)' in code(PAGE)
    fill = page_function("fillTheForm")
    assert fill.index("await quiet();") < fill.index("const root = rootOf(anchor);")
    assert [name for name in files("boards/*.js") if "formless: true" in code(name)] == ["boards/ashby.js"]
    assert "boxes(root)" in page_function("fillTheForm") and "function boxes(root)" in page_function("boxes")
    assert 'anchor: "#application-form input[name=email]"' in code("boards/lever.js")


def test_a_box_that_isn_t_showing_is_not_read():
    assert "if (key && visible(box) && !SKIPPED.has(box.type))" in page_function("boxes")
    seen = page_function("visible")
    assert "return labelShown(box) && box.checkVisibility(CSS_ONLY);" in seen  # a see-through radio needs its label
    assert "box.checkVisibility(box.matches(DROPDOWN) ? CSS_ONLY : SEEN)" in seen
    label = page_function("labelShown")
    assert "const label = box.labels?.[0];" in label and "label?.checkVisibility(SEEN)" in label
    assert "!roomy(label)" in label and "style.clipPath" in label and "style.color" in label  # a real, shown label
    assert "const CSS_ONLY = { checkVisibilityCSS: true };" in code(PAGE)
    assert "const SEEN = { checkOpacity: true, checkVisibilityCSS: true };" in code(PAGE)


def test_a_value_cut_in_half_is_still_well_formed():
    assert ".slice(0, MAX_VALUE).toWellFormed()" in code(PAGE)


def test_the_click_is_inside_tick_after_its_check():
    tick = page_function("tick")
    assert tick.index("box.matches(TICK_BOX) && !box.checked") < tick.index(".click(")
    assert """TICK_BOX = 'input[type="radio"], input[type="checkbox"]';""" in code(PAGE)


def test_only_raise_makes_an_event():
    raise_ = page_function("raise")
    assert raise_.count("dispatchEvent") == 2 and code(PAGE).count("dispatchEvent") == 2
    assert '"input", { bubbles: true }' in raise_ and '"change", { bubbles: true }' in raise_


def test_the_skip_list_names_password_and_the_other_sorts():
    skipped = re.search(r"^const SKIPPED = new Set\(\[(.*?)\]\);$", code(PAGE), re.M)[1]
    assert set(re.findall(r'"(\w+)"', skipped)) == {"hidden", "password", "submit", "button", "reset", "image"}


def test_no_message_from_the_page_carries_an_address():
    messages = re.findall(r"\bask\(\{[^}]*\}", code(PAGE) + code(WATCH) + code(DROPDOWN))
    assert len(messages) == 9  # moved, open, form, more, file, done, watch, and a read of each sort
    assert code(PAGE).count("sendMessage(") == 1 and "sendMessage(" not in code(WATCH) + code(DROPDOWN)
    assert [message for message in messages if re.search(r"address|location|href", message)] == []


def test_the_page_part_never_looks_outside_its_own_frame():
    words = ("window.top", "parent.", "contentWindow", "contentDocument")
    assert [(name, word) for name in page_side() for word in words if word in code(name)] == []


def test_tidy_takes_out_the_same_characters_as_the_app():
    assert f"const CONTROL = /{CONTROL.pattern}/g;" in code(PAGE)


def test_every_why_and_stop_is_one_the_app_knows():
    literals = set(re.findall(r'"([^"\n]*)"', code(PAGE) + code(DROPDOWN)))
    known = {*fill_words.LEFT, *plugin.PAGE_STOPS}
    assert known <= literals
    assert {word for word in literals if re.fullmatch(r"[a-z]+(?:-[a-z]+)+", word)} <= known | {
        "aria-activedescendant", "aria-controls", "aria-disabled", "aria-label", "aria-owns", "aria-readonly",
        "aria-required", "aria-selected",
        "one-time-code",
    }  # fmt: skip


def test_a_page_must_be_where_it_landed_before_anything_is_asked():
    assert 'const landedAt = () => performance.getEntriesByType("navigation")[0]?.name;' in code(PAGE)
    first, second, third = page_function("fillTheForm").splitlines()[1:4]
    assert first == "  const address = landedAt();"
    assert second == '  if (location.href !== address) return ask({ do: "moved" });'
    assert 'ask({ do: "open" })' in third and page_function("fillTheForm").count("location.href") == 1
    assert "call(" not in function("moved")


def test_the_page_s_words_are_read_only_for_the_limit_check():
    assert code(PAGE).count("innerText") == 2
    assert "innerText" in re.search(r"^const whyNoForm = .*$", code(PAGE), re.M)[0]
    assert 'return part.innerText ?? "";' in page_function("textAround")  # only to look for our own PDF's name


def test_begin_is_answered_at_once_and_only_from_this_plugin():
    listener = code(PAGE).partition("onMessage.addListener(")[2]
    assert "async" not in listener.partition("\n")[0] and "reply({ moved: location.href !== landedAt() });" in listener
    assert 'if (sender.id === chrome.runtime.id && message?.do === "begin") run();' in listener


@pytest.mark.parametrize(("name", "line"), LINES_THAT_HOLD_A_RULE)
def test_a_line_that_holds_a_rule_is_still_there(name, line):
    assert line in code(name)


# The popup and the options page


# Custom drop-downs: only what a slip would make unsafe is pinned here. The harness outside the repo is what proves
# they behave


def test_only_the_one_function_presses_and_only_with_these_two_events():
    press = page_function("press", DROPDOWN)
    down, click = press.index('new MouseEvent("mousedown"'), press.index('new MouseEvent("click"')
    asked = press.index("if (!allowed(option, box, root)) return false;")
    assert down < asked < click  # the page's own mousedown can move the option
    assert code(DROPDOWN).count("dispatchEvent") == code(DROPDOWN).count("MouseEvent") == 2
    assert [name for name in files("*.js") if "MouseEvent" in code(name)] == [DROPDOWN]
    assert sorted(name for name in files("*.js") if "dispatchEvent" in code(name)) == [DROPDOWN, PAGE]


def test_an_option_is_pressed_only_after_each_check():
    choose = page_function("choose", DROPDOWN)
    assert code(DROPDOWN).count("press(") == 2  # where it's written, and here
    pressed = choose.index("press(option, box, root)")
    for check in ("stopHere(landedAt(), box)", "only(", "allowed(option, box, root)"):
        assert choose.index(check) < pressed, check
    allowed = page_function("allowed", DROPDOWN)
    for check in ("option.isConnected", "optionsOf(box, root).includes(option)", "wouldPress(option)",
                  ".checkVisibility(SEEN)", '"aria-disabled"'):  # fmt: skip
        assert check in allowed, check
    assert code(DROPDOWN).count("allowed(option, box, root)") == 3  # where it's written, before mousedown, before click
    assert 'if (stopHere(landedAt(), box)) return "cant-set";' in choose
    assert 'if (!option) return "no-choice";' in choose


def test_every_option_is_counted_before_any_is_judged():
    choose = page_function("choose", DROPDOWN)
    assert "only(optionsOf(box, root), (found) => found.textContent, line.value)" in choose
    assert choose.index("only(") < choose.index("allowed(option, box, root)") and "filter(" not in choose


def test_nothing_a_click_would_also_press_may_be_or_hold_the_option():
    presses = re.search(r'^const PRESSES = "(.*)";$', code(DROPDOWN), re.M)[1]
    assert set(presses.split(", ")) == {
        "a", "area", "button", "input", "label", "select", "summary", "textarea", "[role=button]", "[role=link]",
    }  # fmt: skip
    assert "option.closest(PRESSES)" in page_function("wouldPress", DROPDOWN)
    assert "matches(PRESSES)" not in code(DROPDOWN)


def test_no_shadow_part_may_sit_round_the_option_open_or_closed():
    walk = page_function("wouldPress", DROPDOWN)
    assert "for (let node = option; node; node = node.parentElement)" in walk
    assert "chrome.dom.openOrClosedShadowRoot(node)" in walk and ".shadowRoot" not in walk


@pytest.mark.parametrize(
    ("words", "place"),
    [
        ("Country", True),
        ("country", True),
        ("Country*", True),
        (" * State", True),
        ("Location (City)", True),
        ("City", True),
        ("Province", True),
        ("Region", True),
        ("Are you allowed to work in this country?", False),
        ("What country do you live in?", False),
        ("Statement of purpose", False),
        ("Regional office preference", False),
        ("question_7", False),
    ],
)
def test_a_place_is_only_named_at_the_start(words, place):
    pattern = re.search(r"^const PLACE = /(.*)/i;$", code(DROPDOWN), re.M)[1]
    assert bool(re.search(pattern, words, re.I)) is place


def test_a_drop_down_is_left_before_anything_is_written_and_cleaned_up_after():
    pick = page_function("pick", DROPDOWN)
    written = pick.index("box.focus();")
    checks = ('line.kind !== "single"', "closed(box)", '"aria-readonly"', "shown === undefined", "PLACE.test(line.key)",
              "PLACE.test(question(box))", "same(line.value, shown)")  # fmt: skip
    for check in checks:
        assert pick.index(check) < written, check
    after = pick[pick.index("finally") :]
    assert 'if (why) setText(box, "");' in after and after.index("setText(") < after.index("box.blur();")


def test_the_only_list_is_the_one_the_box_names():
    options = page_function("optionsOf", DROPDOWN)
    assert 'for (const name of ["aria-controls", "aria-owns"])' in options and "box.getAttribute(name)" in options
    assert "document.getElementById(id)" in options  # by exact id, in this document
    assert 'list.querySelectorAll("[role=option]")' in options
    assert code(DROPDOWN).count("[role=option]") == 1 and "document.querySelector" not in code(DROPDOWN)
    assert "list !== root && !list.contains(box)" in options  # never html, body or the form
    assert (
        'root.contains(list) || list.getAttribute("role") === "listbox"' in options
    )  # outside the form: a listbox only


def test_the_stop_is_asked_after_the_wait():
    choose = page_function("choose", DROPDOWN)
    waited, looked = choose.index("await menuShown(box, root);"), choose.index("optionsOf(box, root)")
    assert waited < choose.index("stopHere(") < looked


def test_a_read_of_a_drop_down_is_what_it_shows_as_picked():
    picked = page_function("shownPick", DROPDOWN)
    assert "BOARD.dropdown" in picked and ".value" not in picked  # the typed words are never read back as the pick
    assert "if (!shape) return namesList(box) ? markedPick(box, root) : undefined;" in picked
    assert 'getAttribute("aria-selected") === "true"' in code(DROPDOWN)
    assert "control !== root && root.contains(control)" in picked  # a part round the form isn't one drop-down's
    assert 'control.querySelectorAll("input, select, textarea").length !== 1) return undefined;' in picked


def test_only_greenhouse_says_how_a_pick_shows_and_the_words_live_in_its_file():
    assert [name for name in files("boards/*.js") if "dropdown" in code(name)] == ["boards/greenhouse.js"]
    assert [name for name in page_side() if "select__" in code(name)] == ["boards/greenhouse.js"]


# The watcher. What a slip here would make unsafe is held closely, and the bookkeeping only by what comes before what:
# the harness outside the repo is what proves these behave


def top_level_names(name):
    return set(re.findall(r"^(?:const|let|function|async function) (\w+)", code(name), re.M))


def listener(event):
    """A chrome.tabs listener's whole body, which must start at the top level or a sleeping worker never hears it."""
    found = re.search(rf"^chrome\.tabs\.{event}\.addListener\(.*?^\}}\);$", code(BACKGROUND), re.S | re.M)
    assert found, event
    return found[0]


def set_of(name, file):
    """A top-level `new Set([...])`'s strings."""
    found = re.search(rf"^const {name} = new Set\(\[(.*?)\]\);$", code(file), re.M)
    assert found, name
    return set(re.findall(r'"([\w-]+)"', found[1]))


@pytest.mark.parametrize(
    "word", [".click(", "dispatchEvent", "preventDefault", "stopPropagation", "stopImmediatePropagation", "submit("]
)
def test_the_watcher_can_t_press_block_or_delay_anything(word):
    assert word not in code(WATCH)


@pytest.mark.parametrize("name", [WATCH, DROPDOWN])
def test_a_file_before_page_js_only_defines_things(name):
    lines = [line for line in code(name).splitlines() if line and not line.startswith((" ", "}", ")"))]
    assert lines and [line for line in lines if not re.match(r"(?:const|let|function|async function) ", line)] == []


@pytest.mark.parametrize("name", [WATCH, DROPDOWN])
@pytest.mark.parametrize("other", [PAGE, *(f"boards/{site}.js" for site in FORM_PAGES)])
def test_no_top_level_name_is_shared_with_another_page_file(name, other):
    assert not top_level_names(name) & top_level_names(other)  # they share one scope: a repeat would stop the file


def test_the_two_files_before_page_js_share_no_name():
    assert not top_level_names(WATCH) & top_level_names(DROPDOWN)


def test_page_js_starts_the_watcher_once_after_the_fill_and_it_can_t_report_a_stop():
    run = page_function("run")
    assert code(PAGE).count("watch()") == 1
    assert run.index("finally") < run.index("watch()") < run.rindex(".catch(")


def test_only_a_trusted_click_counts_and_that_is_looked_at_first():
    assert [name for name in files("*.js") if "isTrusted" in code(name)] == [WATCH]
    assert "if (!event.isTrusted) return;" in page_function("heard", WATCH).splitlines()[1]


def test_one_click_listener_in_the_capture_phase():
    assert [name for name in page_side() if 'addEventListener("click"' in code(name)] == [WATCH]
    assert code(WATCH).count('addEventListener("click"') == 1
    assert 'document.addEventListener("click", heard, true);' in page_function("watch", WATCH)


def test_a_press_is_read_at_once_and_a_lost_message_is_quiet():
    heard = page_function("heard", WATCH)
    assert "await" not in heard and "async" not in heard
    assert heard.index('state: "clicked"') < heard.index(".catch(")


def test_a_press_must_be_on_a_control_you_can_see_that_holds_no_box():
    heard = page_function("heard", WATCH)
    trusted, sent = heard.index("event.isTrusted"), heard.index('state: "clicked"')
    assert trusted < heard.index("checkVisibility(SEEN)") < sent and trusted < heard.index("HOLDS_A_BOX") < sent


def test_a_press_is_only_a_board_s_named_submit_or_a_real_submit_of_the_form():
    heard = page_function("heard", WATCH)
    assert "isSubmit" in heard and heard.index("formRoot?.contains(") < heard.index('state: "clicked"')
    submit = page_function("isSubmit", WATCH)
    assert submit.index("BOARD.submit") < submit.index("getAttribute")
    assert 'getAttribute("type")' in submit  # `.type` says submit for a <button> that never said so
    assert "node.form === formRoot" in submit


def test_no_board_names_its_submit_until_a_real_form_has_shown_it():
    assert [name for name in files("boards/*.js") if re.search(r"\bsubmit\b", code(name))] == []


def test_a_read_goes_through_boxes_and_skips_what_it_must():
    read = page_function("readForm", WATCH)
    assert "boxes(root)" in read and "list.some(" in read  # one such box in a group is enough
    assert read.index("isSecret") < read.index("continue") < read.index("shownHere")
    assert "if (value !== undefined) values.push(" in read  # a box that can't say what it shows isn't called empty
    assert set_of("SECRET_BOXES", WATCH) == {"current-password", "new-password", "one-time-code"}
    secret = re.search(r"^const isSecret = .*?;$", code(WATCH), re.S | re.M)[0]
    assert ".split(" in secret and "SECRET_QUESTION" in secret  # autocomplete can hold a section as well
    assert 'getAttribute("autocomplete")' in secret  # the property reads empty for words it doesn't know
    question = re.search(r"^const SECRET_QUESTION = /(.*)/i;$", code(WATCH), re.M)[1]
    assert [bool(re.search(question, text, re.I)) for text in ("Password", "Passcode", "PIN", "Pinterest")] == [
        True, True, True, False,
    ]  # fmt: skip
    assert "shownHere" not in code(PAGE) and "innerText" not in code(WATCH)  # the fill's own read-back stays as it is


def test_a_select_on_its_placeholder_is_empty_and_a_ticked_box_still_shows():
    here = page_function("shownHere", WATCH)
    assert '"SELECT"' in here and "box.checked" in here and "box.value" in here


def test_one_watcher_at_a_time_and_only_on_the_page_it_landed_on():
    watch = page_function("watch", WATCH)
    assert watch.index("if (watching) return;") < watch.index("watching = true;") < watch.index("await")
    assert watch.index("landedAt()") < watch.index('ask({ do: "watch" })')
    assert "finally" in watch and watch.index("await quiet();") < watch.index("rootOf(anchored())")


def test_a_look_goes_only_from_where_the_page_landed_and_a_stop_ends_it():
    look = page_function("look", WATCH)
    assert look.index("landedAt()") < look.index("readForm(formRoot)") < look.index('ask({ do: "read"')
    assert "reply?.stop" in look


def test_the_background_starts_a_watcher_only_for_a_fill_that_is_out():
    watch = function("watch")
    assert "||" not in watch and watch.index("ticket") < watch.index("&&") < watch.index("answered")
    assert "await onForm(tabId, record)" in watch and "call(" not in watch


def test_a_read_is_checked_before_it_is_sent():
    read = function("sendRead")
    first = read.index("call(")
    for check in ("record?.ticket", "READ_STATES.has(state)", "Array.isArray(values)", "sender.url === record.address",
                  "await onForm(tabId, record)"):  # fmt: skip
        assert read.index(check) < first, check
    assert set_of("READ_STATES", BACKGROUND) == {"reread", "clicked"}


def test_what_is_saved_after_a_read_is_the_record_as_it_is_then():
    read = function("sendRead")
    after = read[read.index("call(") :]
    assert after.index("await recordOf(tabId)") < after.index("keep(")
    assert "...latest" in after and "...record" not in after


def test_a_refused_key_ends_the_fill_as_a_lost_ticket_does():
    assert "NO_FILL.has(answer.body.error)" in function("sendRead")
    assert set_of("NO_FILL", BACKGROUND) == {"no-ticket", "no-key", "wrong-plugin"}


def test_a_press_on_its_way_is_held_from_before_anything_is_awaited():
    read = function("read")
    assert "await" not in read and "async" not in read
    assert read.index("sendRead(") < read.index("pressing.set(")
    assert read.index('"clicked"') < read.index("pressing.set(")  # a reread holds nothing up
    assert read.index(".catch(") < read.index("pressing.set(")  # a failed press can't stop `gone`
    assert "pressing.delete(" in read


@pytest.mark.parametrize(("event", "after"), [("onRemoved", "leftForm(tabId)"), ("onUpdated", "recordOf(tabId)")])
def test_a_leaving_tab_waits_for_a_press_on_its_way_first(event, after):
    body = listener(event)
    assert body.index("await pressing.get(tabId);") < body.index(after)


def test_a_tab_that_left_says_gone_with_nothing_read():
    assert 'state: "gone", values: [], left: []' in function("leftForm")


def test_closing_the_tab_says_so_and_forgets_its_record():
    removed = listener("onRemoved")
    assert removed.index("leftForm(tabId)") < removed.index("chrome.storage.session.remove(")


def test_a_reload_isn_t_leaving():
    updated = listener("onUpdated")
    assert updated.index("tab.url === record.address") < updated.index("leftForm(tabId")


def test_leaving_never_wipes_a_ticket_the_tab_took_meanwhile():
    updated = listener("onUpdated")
    gone = "await leftForm(tabId, movedOn(record, tab));"
    assert updated.index(gone) < updated.rindex("await recordOf(tabId)") < updated.index("keep(")
    assert "latest?.ticket === record.ticket" in updated


# The thank-you address


def test_no_board_file_of_the_plugin_holds_a_sign():
    assert [name for name in files("boards/*.js") if "thanks" in code(name).lower()] == []


def test_the_only_sign_is_the_one_the_app_sent():
    assert "answer.body.thanks" in function("open") and code(BACKGROUND).count("answer.body.thanks") == 1
    assert "thanks" not in code(WATCH).lower() and "thanks" not in code(PAGE).lower()
    assert "thanked" not in handlers("PAGE")  # nothing a page says can start this


def test_a_sign_is_said_with_nothing_read_and_believed_only_if_recorded():
    said = function("saidThanks")
    assert 'state: "thanked", values: [], left: []' in said
    assert said.index("answer.body.recorded") < said.index('flag(tabId, "OK")')
    assert said.index("await recordOf(tabId);") < said.index("recorded: true")


def test_a_press_is_timed_only_when_the_app_took_it():
    read = function("sendRead")
    assert read.index("answer.status !== 200") < read.index("clickedAt")


def test_an_address_sign_needs_a_press_and_the_same_origin_and_comes_before_gone():
    at = function("atThanksPage")
    assert "record.thanks" in at and "record.clickedAt" in at
    assert "originOf(tab.url) === originOf(record.address)" in at and ".endsWith(" in at
    updated = listener("onUpdated")
    assert updated.index("atThanksPage(record, tab)") < updated.index("saidThanks(") < updated.index("leftForm(tabId")


def test_where_the_tab_went_after_a_press_is_sent_as_its_site_and_path_alone():
    moved = function("movedOn")
    assert "record.clickedAt" in moved and "Date.now() - record.clickedAt > PRESS_MS" in moved
    assert "originOf(tab.url) !== originOf(record.address)" in moved
    assert "pageOf(went.pathname) === pageOf(new URL(record.address).pathname)" in moved
    assert "? null : went.origin + went.pathname" in moved
    page = function("pageOf")  # the same page as the dashboard's fills._page says
    assert ".replace(/%[0-9a-f]{2}/gi," in page and "String.fromCharCode(parseInt(code.slice(1), 16))" in page
    assert '.replace(/\\/+$/, "").toLowerCase()' in page
    assert "search" not in moved and "hash" not in moved and "href" not in moved  # never the part after ? or #
    assert "const PRESS_MS = 2 * 60_000;" in code(BACKGROUND)
    assert "...(after ? { after } : {})" in function("leftForm")
    assert "leftForm(tabId);" in listener("onRemoved")  # a closed tab went nowhere


# Reading a form


def test_a_ticket_may_only_be_for_a_fill_or_a_read():
    assert set_of("MODES", BACKGROUND) == {"fill", "read"}
    assert "MODES.has(answer.body.mode)" in function("open")


def test_a_read_form_ends_the_ticket_here_and_sends_back_no_pack():
    form = function("form")
    branch = form[form.index('reason === "read"') : form.index("answer.status === 400")]
    assert (
        'flag(tabId, "OK")' in branch and 'stop: "known"' in branch and "pack" not in branch and "ticket" not in branch
    )


def test_page_js_doesn_t_know_a_read_from_a_fill():
    assert "mode" not in code(PAGE) and '"read"' not in page_function("fillTheForm")


def test_the_popup_says_a_read_in_plain_words():
    assert '"read"' in function("status") and '"reading"' in function("status")
    assert "Reading this form…" in code(POPUP)
    assert "The form was read. Go back to the job's box and reload it." in code(POPUP)


# The guide


def guide():
    return " ".join((PLUGIN.parent / "docs" / "submitting.md").read_text("utf-8").split())


def test_the_guide_opens_with_what_to_read_before_a_first_fill():
    text = guide()
    opening, _, rest = text.partition(" ## Read this before your first fill")
    first, _, _ = rest.partition("## ")
    # only the quick start (connecting, no filling) comes before the warnings, and it sends you to them first
    assert rest and re.findall(r"(?<!#)## (\w+)", opening) == ["Quick"]
    assert "Before your first fill, read [Read this before your first fill]" in opening
    for number, words in enumerate(
        (
            "Fill only jobs you would apply to",
            "close other tabs on that same site",
            "Load a copy of the plugin",
            "a Chrome profile that holds only this plugin",
            "The key sits unencrypted",
            "Fixes don't arrive by themselves",
        ),
        start=1,
    ):
        assert f"{number}. **" in first and words in first


@pytest.mark.parametrize("word", ["Fill in browser", ".claude", "Claude", " AI "])
def test_the_guide_is_for_the_public(word):
    assert word not in guide()


def test_the_guide_says_what_a_page_can_do():
    text = guide()
    assert "a script on the page can change them: read them before you fill" in text
    assert "each answer waits for you to press Use" in text
    assert "It looks sent. If the site took it, press I submitted it." in text
    assert "a page can also make a click of yours count as that press" in text
    assert "a password, passcode or PIN" in text
    assert "On Ashby nothing is noticed yet" in text and "Save draft" in text
    assert "the saved form stays" in text
    assert "Use works for a file too" in text
    assert "While it watches the form, it never reads a password box" in text
    assert "Reload this page to see how it went" in text
    assert "if its name differs" in text
    assert "A custom drop-down is one of these for now" not in text
    assert "only when exactly one choice has the answer's whole words" in text
    assert "a question that starts with a country, place or state" in text
    assert "Stay on the form's tab while it fills" in text
    assert "the site may have seen your answer typed in" in text


def test_the_developer_guide_holds_what_must_come_before_a_site_is_switched_on():
    text = " ".join((PLUGIN.parent / "docs" / "adding-a-board-type.md").read_text("utf-8").split())
    assert "Before any site is switched on" in text
    for words in ("Take the automatic write away", "refuse `thanked` on toolbar tickets",
                  "looks like the site's thank-you", "a value with a line break"):  # fmt: skip
        assert words in text


def test_the_developer_guide_says_what_a_board_needs_for_its_drop_downs():
    text = " ".join((PLUGIN.parent / "docs" / "adding-a-board-type.md").read_text("utf-8").split())
    assert "A site's drop-downs" in text and "`dropdown`" in text
    assert all(f"`{word}`" in text for word in ("control", "picked", "empty"))


def test_a_read_of_too_few_questions_says_so():
    assert "This read found too few of the form's questions, so the saved form stays." in code(POPUP)
    assert '["too-few", ' in code(POPUP)


def test_a_press_s_words_go_wherever_a_ticket_goes():
    assert "looks" in function("noTicket")
    for found in (function("sendRead"), function("fill"), listener("onUpdated")):
        assert "noTicket(" in found


def test_a_late_answer_updates_the_not_sent_list_on_the_record_as_it_is_now():
    more = function("more")
    assert "await keep(tabId, { ...latest, unsent: notSent(answer.body.unsent) });" in more
    assert more.index("if (latest?.ticket !== record.ticket) return {};") < more.index("unsent: notSent(")


@pytest.mark.parametrize("name", ["form", "done", "more"])
def test_a_save_after_a_call_looks_at_the_record_again(name):
    found = function(name)
    assert found.index('call("') < found.rindex("await recordOf(tabId);")


def test_the_popup_says_it_looks_sent_and_that_a_read_was_lost():
    popup = code(POPUP)
    assert "It looks sent" not in popup and "You pressed Submit here: say what happened in the job's box." in popup
    assert "The latest read of this form couldn't be saved." in popup and "last good one" not in popup
    assert "Check the form before you press Submit yourself." in popup
    assert "The site showed its thank-you page after your press of Submit, so this was recorded." in popup


def test_the_popup_says_where_a_fill_may_have_gone_and_what_filling_shares():
    popup = code(POPUP)
    assert ELSEWHERE in popup and HONEST in popup
    assert (
        "This tab was reloaded, so the form may be empty: a reload doesn't fill again. Press Fill to start over."
        in popup
    )
    assert (
        "Open any page of the dashboard (log in if it asks), then press Fill again. The plugin only works while the "
        "dashboard was used in the last 5 minutes." in popup
    )
    assert security.PLUGIN_ACTIVE_SECONDS == 5 * 60  # the popup's words say it
    assert "Reload this tab: the fill starts by itself." in popup
    assert "the plugin stops wherever this check shows" in popup
    assert "textContent" in popup


def test_the_popup_has_no_words_for_what_the_app_never_sends_it():
    assert "too-many-fields" not in code(POPUP)
    assert "This page isn't the form of one of your jobs." in code(POPUP)


def test_the_options_page_s_failure_words_say_nothing_new_was_kept():
    assert "nothing was kept" not in code(OPTIONS) and code(OPTIONS).count("nothing new was kept") == 5


def test_the_options_page_says_where_the_plugin_talks_and_keeps_no_key():
    page = " ".join(code("options.html").split())
    assert "port 8765" in page and "your own Tailscale network" in page and 'type="password"' in page
    assert page.count("<input") == 1 and page.count("<button") == 1  # one box, one button
    warning, _, after = page.partition("<input")  # before the box
    assert "Use only a code you made yourself" in warning and "what you type into them" in warning
    assert "remove this plugin from Chrome" in warning
    assert "if it can't, nothing is sent. Someone else's code would pass that check." in after
    assert "chrome.runtime.sendMessage" in code(OPTIONS) and "chrome.storage" not in code(OPTIONS)
