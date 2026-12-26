"""The settings contract: a redesign of the Settings pages may move things around, but may not lose a setting.

read_page() turns the <main> part of a page into plain data and lost() says what a new page no longer offers.

Compared exactly, so anything added fails too: forms, their fields (kind, offered values, limits and other
attributes), what a browser would send with nothing touched, submit buttons, and which button Enter presses.
Compared for loss only, so extras are fine: links and their state notes, warnings (class "error", bold words),
consent sentences, result messages, values shown in <code>, scripts, hx-* attributes and section anchors. Other plain
words (hints, "saved" / "not saved", table cells) are not compared.

Allowed: moving, reordering and re-wrapping; new classes or hidden panels; a select turned into radios or into an
on/off switch (hidden "off", then a checkbox); a repeated Save button; plain buttons; nameless boxes outside every
form; "tab=" in an address. Field labels and button words are recorded for reading, never compared.

SCENARIOS renders every Settings page of the app in each state it can show, on made-up data, and settings_contract.json
holds what each offered when recorded. Re-recording (RECORD_SETTINGS_CONTRACT=1) is never routine: only with the
manager's yes, as it accepts whatever the pages now lack.
"""

import json
import os
import re
from datetime import date
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import LIST, add_job, csrf, log_in
from keyring.errors import KeyringLocked
from test_web_phone import PHONE, laptop, phone, phone_login, serve  # noqa: F401 (fixtures)
from test_web_settings import form as settings_boxes
from test_web_settings import settings_file  # noqa: F401 (a fixture)

from app import llm, questionnaire
from app.gmail.client import CLIENT_ID, CLIENT_SECRET, REFRESH
from app.keychain import set_secret
from app.llm import ollama
from app.scoring import files
from app.sources import usajobs
from app.web import actions, background, gmail_settings, key_list, main, setup_flow

VOID = set("area base br col embed hr img input link meta source track wbr".split())
ATTRIBUTES = (
    "min max step maxlength minlength required pattern accept autocomplete inputmode spellcheck readonly disabled "
    "placeholder multiple"
).split()
CHOICES = {"select", "radio", "checkbox"}
CONSENTS = {"confirm", "tick", "anyway", "replace"}
ANCHORS = set(
    "roles lists boards phonebook feeds stopped scoring model "
    "filling tracker gmail automatic politeness data look".split()
)
EXACT = ("method", "action", "enctype", "novalidate", "autocomplete", "fields", "sends", "buttons", "enter")


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.parent, self.children = tag, parent, []
        self.attrs = {name: value or "" for name, value in attrs}

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def above(self):
        node = self.parent
        while node:
            yield node
            node = node.parent

    def has_class(self, *names):
        return bool(set(names) & set(self.attrs.get("class", "").split()))

    def raw(self, skip=lambda node: False):
        return "".join(
            child if isinstance(child, str) else "" if skip(child) else child.raw(skip) for child in self.children
        )

    def words(self, skip=lambda node: False):
        return " ".join(self.raw(skip).split())


class Tree(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.root = self.here = Node("", [], None)
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.here)
        self.here.children.append(node)
        if tag not in VOID:
            self.here = node

    def handle_endtag(self, tag):
        node = self.here
        while node.parent and node.tag != tag:
            node = node.parent
        self.here = node.parent or self.here

    def handle_data(self, data):
        self.here.children.append(data)


def ordered(items):
    return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))


def without_tab(url):
    return re.sub(r"[?&](?=#|$)", "", re.sub(r"(?<=[?&])tab=[^&#]*&?", "", url))


def kind(node):
    return node.tag if node.tag in ("select", "textarea") else node.attrs.get("type", "").lower() or "text"


def is_button(node):
    if node.tag == "button":
        return kind(node) not in ("button", "reset")
    return node.tag == "input" and kind(node) in ("submit", "image")


def is_field(node):
    if node.tag == "input":
        return kind(node) not in ("submit", "image", "button", "reset")
    return node.tag in ("select", "textarea")


def disabled(node):
    return "disabled" in node.attrs or any(a.tag == "fieldset" and "disabled" in a.attrs for a in node.above())


def value_of(node, default=""):
    value = node.attrs.get("value", default)
    # Differs from session to session, so only its presence can be recorded.
    return "<token>" if value and node.attrs.get("name") == "csrf_token" else value


def options(select):
    """(value, selected, disabled) of each option."""
    return [
        (
            node.attrs.get("value", node.words()),
            "selected" in node.attrs,
            "disabled" in node.attrs or (node.parent.tag == "optgroup" and "disabled" in node.parent.attrs),
        )
        for node in select.walk()
        if node.tag == "option"
    ]


def field(controls):
    """One name's controls, in document order, as one field."""
    kinds = [kind(control) for control in controls]
    choice = bool(CHOICES & set(kinds))
    if choice:
        kinds = ["choice", *(k for k in kinds if k not in CHOICES | {"hidden"})]
    attrs = {name: c.attrs[name] for c in controls for name in ATTRIBUTES if name in c.attrs}
    if any(disabled(control) for control in controls):
        attrs["disabled"] = ""
    record = {"kind": ",".join(sorted(kinds)), "attrs": attrs}
    if not choice and set(kinds) != {"hidden"}:
        return record
    possible = {None}  # None: the name is not sent at all
    for control in controls:
        if disabled(control):
            continue
        if kind(control) == "hidden":
            possible = {value_of(control)}
        elif kind(control) in ("checkbox", "radio"):
            possible.add(value_of(control, "on"))
            if kind(control) == "radio" and "checked" in control.attrs:
                possible.discard(None)
        elif kind(control) == "select":
            offered = {value for value, _, off in options(control) if not off}
            if "multiple" in control.attrs:
                possible |= offered
            elif offered:
                possible = offered
    return record | {"values": sorted(possible - {None}), "can_be_absent": None in possible}


def sent(control):
    """What a browser submits for an untouched control."""
    if kind(control) == "select":
        offered = options(control)
        chosen = [option for option in offered if option[1]]
        if "multiple" not in control.attrs:
            chosen = chosen[-1:] or [option for option in offered if not option[2]][:1]
        return [value for value, _, off in chosen if not off]
    if kind(control) == "textarea":
        return [re.sub(r"\A\r?\n", "", control.raw())]
    if kind(control) in ("checkbox", "radio"):
        return [value_of(control, "on")] if "checked" in control.attrs else []
    return ["<file>"] if kind(control) == "file" else [value_of(control)]


def label_words(control):
    labels = [a for a in control.above() if a.tag == "label"]
    if "id" in control.attrs:
        root = [control, *control.above()][-1]
        labels += [n for n in root.walk() if n.tag == "label" and n.attrs.get("for") == control.attrs["id"]]
    return [label.words(skip=lambda n: n.tag in ("select", "textarea")) for label in labels]


def read_form(form, controls):
    """One form and its controls; `form` is None for named controls that belong to no form."""
    attrs = form.attrs if form else {}
    named, nameless, sends, labels, consents = {}, [], {}, {}, []
    for control in filter(is_field, controls):
        name = control.attrs.get("name", "")
        if not name:
            nameless.append(field([control]))
            continue
        named.setdefault(name, []).append(control)
        if not disabled(control):
            for value in sent(control):
                sends[name] = value
        words = label_words(control)
        labels.setdefault(name, set()).update(words)
        if name in CONSENTS and kind(control) == "checkbox":
            consents += [[name, sentence] for sentence in words]
    fields = {name: [field(group)] for name, group in named.items()}
    if nameless:
        fields[""] = ordered(nameless)

    buttons = [control for control in controls if is_button(control)]
    identities = [
        [
            b.attrs.get("name", ""),
            value_of(b),
            disabled(b),
            without_tab(b.attrs.get("formaction", "")),
            b.attrs.get("formmethod", "").lower(),
        ]
        for b in buttons
    ]
    method = attrs.get("method", "get").lower() if form else ""
    action = without_tab(attrs.get("action", ""))
    # Hidden fields that are alone under their name tell apart forms with the same address.
    marks = [
        f"{name}={','.join(records[0]['values'])}"
        for name, records in sorted(fields.items())
        if name not in ("", "csrf_token") and records[0]["kind"] == "hidden"
    ]
    return {
        "form": " ".join([method, action, *marks]) if form else "outside any form",
        "method": method,
        "action": action,
        "enctype": attrs.get("enctype", ""),
        "data": {name: value for name, value in sorted(attrs.items()) if name.startswith("data-")},
        "novalidate": "novalidate" in attrs,
        "autocomplete": attrs.get("autocomplete"),
        "fields": dict(sorted(fields.items())),
        "sends": dict(sorted(sends.items())),
        "buttons": ordered([list(one) for one in {tuple(identity) for identity in identities}]),
        "enter": identities[0] if identities else None,
        "button_words": sorted({b.words() or value_of(b) for b in buttons}),
        "labels": {name: sorted(words) for name, words in sorted(labels.items())},
        "consents": sorted(consents),
    }


def read_link(a):
    href = a.attrs["href"]
    if re.match(r"/settings([?#]|$)", href):
        href = re.sub(r"#(map|group)-.*", "", without_tab(href))
    notes = [
        span.words(skip=lambda n: n.has_class("sr-only"))
        for span in a.walk()
        if span.tag == "span" and span.has_class("state", "hint")
    ]
    extras = {name: a.attrs.get(name) for name in ("target", "rel", "download")}
    return {"href": href, **extras, "text": a.words(), "notes": sorted(notes)}


def replaced_navigation(node):
    """Places whose links don't count: the future search results and the old breadcrumb and section menus."""
    return "data-search-list" in node.attrs or (
        node.tag == "nav" and (node.has_class("crumb") or node.attrs.get("aria-label", "").startswith("Settings: "))
    )


def read_page(html):
    root = Tree(html).root
    main = next((node for node in root.walk() if node.tag == "main"), root)  # no <main>: a part a page reloads
    nodes = list(main.walk())
    forms = [node for node in nodes if node.tag == "form"]
    by_id = {form.attrs["id"]: form for form in reversed(forms) if "id" in form.attrs}
    owned = {form: [] for form in forms}
    for node in nodes:
        if not (is_field(node) or is_button(node)):
            continue
        if "form" in node.attrs:
            owner = by_id.get(node.attrs["form"])
        else:
            owner = next((a for a in node.above() if a.tag == "form"), None)
        if owner or node.attrs.get("name"):
            owned.setdefault(owner, []).append(node)
    links = [
        read_link(node)
        for node in nodes
        if node.tag == "a"
        and "href" in node.attrs
        and not node.attrs["href"].startswith("#")
        and not any(replaced_navigation(n) for n in [node, *node.above()])
    ]
    return {
        "forms": ordered([read_form(form, controls) for form, controls in owned.items()]),
        "nested_forms": sorted(
            without_tab(f.attrs.get("action", "")) for f in forms if any(a.tag == "form" for a in f.above())
        ),
        "links": ordered(links),
        "warnings": sorted({n.words() for n in nodes if n.has_class("error") or n.tag in ("strong", "b")} - {""}),
        "scripts": sorted({n.attrs["src"] for n in nodes if n.tag == "script" and "src" in n.attrs}),
        "hx": sorted({f"{name}={value}" for n in nodes for name, value in n.attrs.items() if name.startswith("hx-")}),
        "anchors": sorted(ANCHORS & {n.attrs.get("id") for n in nodes}),
        "messages": sorted({n.words() for n in nodes if n.has_class("result") or n.tag == "code"} - {""}),
    }


def lost_in_forms(before, now):
    lines = []
    for identity in sorted({form["form"] for form in before + now}):
        old, new = (
            sorted(
                (f for f in forms if f["form"] == identity),
                key=lambda f: json.dumps([f[key] for key in EXACT], sort_keys=True),
            )
            for forms in (before, now)
        )
        if len(old) != len(new):
            lines.append(f"form [{identity}]: there were {len(old)}, now {len(new)}")
        for a, b in zip(old, new, strict=False):
            for key in EXACT:
                if a[key] == b[key]:
                    continue
                if not isinstance(a[key], dict):
                    lines.append(f"form [{identity}] {key}: {a[key]} -> {b[key]}")
                    continue
                lines += [
                    f"form [{identity}] {key} '{name}': {a[key].get(name)} -> {b[key].get(name)}"
                    for name in sorted(a[key].keys() | b[key].keys())
                    if a[key].get(name) != b[key].get(name)
                ]
        markers = {marker for form in new for marker in form["data"].items()}
        lines += [
            f"form [{identity}] lost {name}={value}"
            for form in old
            for name, value in form["data"].items()
            if (name, value) not in markers
        ]
        consents = [consent for form in new for consent in form["consents"]]
        lines += [
            f"form [{identity}] consent sentence of '{name}' lost: {sentence}"
            for form in old
            for name, sentence in form["consents"]
            if not still_said(sentence, [words for other, words in consents if other == name])
        ]
    return lines


def still_said(sentence, texts):
    """A sentence may move into a longer one; a few words ("Add", "never saved") must still stand on their own."""
    return sentence in texts or (len(sentence.split()) > 3 and any(sentence in text for text in texts))


def lost(before, now):
    """Readable lines saying what `now` no longer keeps from `before`; [] means the contract holds."""
    lines = [f"a form sits inside another form: {action}" for action in now["nested_forms"]]
    lines += lost_in_forms(before["forms"], now["forms"])
    for link in before["links"]:
        same = [other for other in now["links"] if other["href"] == link["href"]]
        if not any(all(other[key] == link[key] for key in ("target", "rel", "download")) for other in same):
            lines.append(f"link lost: {link['href']} ({link['text']})")
        lines += [
            f"note lost from the link to {link['href']}: {note}"
            for note in link["notes"]
            if not any(note in other["text"] for other in same)
        ]
    for key in ("warnings", "messages"):
        lines += [f"{key} lost: {text}" for text in before[key] if not still_said(text, now[key])]
    for key in ("scripts", "hx", "anchors"):
        lines += [f"{key} lost: {item}" for item in before[key] if item not in now[key]]
    return lines


# Self-tests, on a made-up page.

NICKNAME = '<label>Nickname <input name="nickname" maxlength="20" autocomplete="off" value="Pip"></label>'
APPLES = '<label>Apples <input name="apples" type="number" min="1" max="9" step="1" required value="3"></label>'
LAMP = '<select name="lamp"><option value="on">on</option><option value="off" selected>off</option></select>'
FRUIT = '<select name="fruit"><option>plum</option><option selected>fig</option></select>'
SAVE = '<button type="submit">Save key</button>'
REMOVE = '<button type="submit" name="remove" value="1">Remove key</button>'
GATE = '<form method="post" action="/gate"><button>Open gate</button></form>'
NOTE = '<span class="state"><span class="sr-only">: </span>Two sheds</span>'
LINK = f'<a href="/shed/map">Map {NOTE}</a>'
ERROR = '<p class="error">The shed is locked.</p>'
SCRIPT = '<script src="/static/shed.js"></script>'
RESULT = '<p class="result">Gate opened.</p><p>Kept in <code>shed/notes</code>.</p>'
HIDDEN_OFF = '<input type="hidden" name="lamp" value="off">'
LAMP_BOX = '<input type="checkbox" name="lamp" value="on">'
PAGE = f"""<main>
<nav class="crumb"><a href="/elsewhere">Back</a></nav>
{ERROR}
{RESULT}
<section id="roles">
<form method="post" action="/shed" data-unsaved>
<input type="hidden" name="csrf_token" value="made-up">
<input type="hidden" name="kind" value="local">
{NICKNAME}
{APPLES}
<label>Lamp {LAMP}</label>
<label>Fruit {FRUIT}</label>
<label><input type="checkbox" name="confirm"> I agree to water the fern</label>
<p hx-get="/shed/count">Rain is <strong>never saved</strong>.</p>
{SAVE}
{REMOVE}
</form>
</section>
{GATE}
{LINK}
{SCRIPT}
</main>"""


def changed(*swaps, page=PAGE):
    for old, new in swaps:
        assert old in page
        page = page.replace(old, new, 1)
    return page


def against_page(*swaps):
    return lost(read_page(PAGE), read_page(changed(*swaps)))


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        (NICKNAME, "", "nickname"),
        ("<option>plum</option>", "", "fruit"),
        ("<option>plum", "<option disabled>plum", "fruit"),
        ('value="Pip"', 'value="Pop"', "sends 'nickname'"),
        ("<option selected>fig", "<option>fig", "sends 'fruit'"),
        ('min="1" ', "", "apples"),
        ('min="1"', 'min="2"', "apples"),
        ('max="9" ', "", "apples"),
        ('max="9"', 'max="8"', "apples"),
        ('step="1" ', "", "apples"),
        ('step="1"', 'step="2"', "apples"),
        ('maxlength="20" ', "", "nickname"),
        ('maxlength="20"', 'maxlength="2"', "nickname"),
        ("required ", "", "apples"),
        ('type="number" ', "", "apples"),
        ('type="number"', 'type="range"', "apples"),
        ('autocomplete="off" ', "", "nickname"),
        (NICKNAME, f"<fieldset disabled>{NICKNAME}</fieldset>", "disabled"),
        (REMOVE, "", "buttons"),
        (SAVE, "", "enter"),
        ('name="remove"', 'name="drop"', "buttons"),
        ('value="1"', 'value="2"', "buttons"),
        (f"{SAVE}\n{REMOVE}", f"{REMOVE}\n{SAVE}", "enter"),
        ("</form>", '<input name="extra"></form>', "extra"),
        (GATE, "", "/gate"),
        ('action="/gate"', 'action="/door"', "/door"),
        (" data-unsaved", "", "data-unsaved"),
        (LINK, "", "link lost"),
        (LINK, f"<div data-search-list>{LINK}</div>", "link lost"),
        (NOTE, "", "Two sheds"),
        (ERROR, "", "locked"),
        ("<strong>never saved</strong>", "never saved", "never saved"),
        ("<strong>never saved</strong>", "<strong>it is never saved</strong>", "warnings lost"),
        (RESULT, "", "messages lost: Gate opened."),
        ("<code>shed/notes</code>", "the notes", "messages lost: shed/notes"),
        ("water the fern", "water the cactus", "consent"),
        (LAMP, LAMP_BOX + HIDDEN_OFF, "lamp"),
        (' id="roles"', "", "roles"),
        (SCRIPT, "", "shed.js"),
        (' hx-get="/shed/count"', "", "hx-get"),
    ],
)
def test_a_loss_is_reported(old, new, said):
    assert said in "\n".join(against_page((old, new)))


@pytest.mark.parametrize(
    "swaps",
    [
        [(LAMP, '<input type="radio" name="lamp" value="on"><input type="radio" name="lamp" value="off" checked>')],
        [(LAMP, HIDDEN_OFF + LAMP_BOX)],
        [(GATE, ""), ("<main>", f"<main>{GATE}")],
        [(NICKNAME, ""), (APPLES, f"<div>{APPLES}</div><div>{NICKNAME}</div>")],
        [
            ('<section id="roles">', '<div class="tab"><section id="roles" class="pane" hidden>'),
            (GATE, f"</div>{GATE}"),
        ],
        [(SAVE, SAVE + SAVE)],
        [(SAVE, f'<button type="button">Peek</button>{SAVE}')],
        [("<main>", '<main><input type="search">')],
        [('action="/gate"', 'action="/gate?tab=yard"')],
        [(" data-unsaved", " data-unsaved data-bar")],
        [(GATE, '<button form="gate">Open gate</button><form method="post" action="/gate" id="gate"></form>')],
        [("</main>", '<a href="/new">New</a><p class="error">Mind the step.</p></main>')],
    ],
)
def test_a_new_layout_keeps_the_contract(swaps):
    assert against_page(*swaps) == []


def test_a_nested_form_is_reported_even_when_it_was_there_before():
    page = read_page(changed(("</form>", '<form action="/inner"></form></form>')))
    assert "a form sits inside another form: /inner" in lost(page, page)


def test_two_forms_with_the_same_identity_are_both_kept():
    twice = read_page(changed((GATE, GATE + GATE)))
    assert lost(twice, read_page(PAGE)) == ["form [post /gate]: there were 2, now 1"]
    assert lost(twice, twice) == []


def test_reads_what_a_browser_would_send():
    page = read_page(
        '<main><form method="post" action="/a?x=1&tab=b"><input type="hidden" name="csrf_token" value="made-up">'
        '<textarea name="notes">\n\nhello</textarea><input type="checkbox" name="no"><input type="checkbox" name="yes" '
        'checked><select name="pick"><option>a</option><option>b</option></select><input type="file" name="photo">'
        '<input name="off" disabled value="x"><input value="nameless"></form></main>'
    )
    [form] = page["forms"]
    assert form["sends"] == {"csrf_token": "<token>", "notes": "\nhello", "photo": "<file>", "pick": "a", "yes": "on"}
    assert form["action"] == "/a?x=1"
    assert json.loads(json.dumps(page)) == page


def test_links_to_the_settings_page_are_one_address():
    hrefs = ["/settings?tab=a", "/settings#map-a", "/settings#group-a", "/settings?tab=a#model", "/x?member=writer"]
    page = read_page("<main>" + "".join(f'<a href="{href}">Go</a>' for href in hrefs) + "</main>")
    assert sorted(link["href"] for link in page["links"]) == [
        "/settings",
        "/settings",
        "/settings",
        "/settings#model",
        "/x?member=writer",
    ]


def test_a_part_a_page_reloads_is_read_whole():
    page = read_page('<div hx-get="/shed/count"><p class="error">The shed is locked.</p></div>')
    assert (page["warnings"], page["hx"]) == (["The shed is locked."], ["hx-get=/shed/count"])


# Every Settings page as it is today.

BASELINE = Path(__file__).with_name("settings_contract.json")
DOWNLOADED = ["gemma4:26b-a4b-it-q8_0", "qwen3:14b"]
PRETEND = "made-up-value-123"
MAILBOX = "person@example.com"
A, B = "https://a.example/v1", "https://b.example/v1"
SCORING = "https://scoring.example.net/v1"
GEMMA = {"service": "ollama", "model": DOWNLOADED[0]}
CLAUDE = {"service": "anthropic", "model": "claude-opus-5-5", "key_name": "anthropic", "thinking": "high"}
GPT = {
    "service": "openai-compatible", "model": "gpt-6.1-sol", "address": "https://api.openai.com/v1",
    "key_name": "openai",
}  # fmt: skip
CLOUD = {"service": "openai-compatible", "model": "my-model", "address": SCORING}
SCENARIOS = {}  # name: function(site) -> the page's reply


def scenario(function):
    SCENARIOS[function.__name__.replace("_", " ")] = function
    return function


def own(address, **more):
    return {"service": "openai-compatible", "model": "my-model", "address": address} | more


@pytest.fixture
def site(settings_file, client, data_dir, conn, fake_keychain, monkeypatch, tmp_path, request):  # noqa: F811
    """The logged-in dashboard on made-up settings; no Ollama, scoring files or keychain of this computer."""
    log_in(client)
    monkeypatch.setattr(ollama, "installed", lambda role: DOWNLOADED)
    monkeypatch.setattr(ollama, "status", lambda role: (True, f"Ollama is running and {role.model} is downloaded."))
    monkeypatch.setattr(files, "cache_dir", lambda: tmp_path / "no-scoring-files")

    def post(path, /, **fields):
        return client.post(path, data=fields | {"csrf_token": csrf(client)})

    def save(**sections):
        assert actions.update_settings(lambda old: old | sections) is None

    def sql(statement, *values):
        with conn:
            return conn.execute(statement, values).lastrowid

    return SimpleNamespace(
        get=client.get, post=post, save=save, sql=sql, conn=conn, app=client.app, data=data_dir, tmp=tmp_path,
        file=settings_file, keychain=fake_keychain, patch=monkeypatch, fixture=request.getfixturevalue,
    )  # fmt: skip


def damaged(site, path):
    site.file.write_text("ai: [", encoding="utf-8")
    return site.get(path)


def locked(site):
    def refuse(*args):
        raise KeyringLocked("locked")

    site.patch.setattr(site.keychain, "get_password", refuse)


def keys(*names):
    for name in names:
        set_secret(name, PRETEND)


def through_phone(site, path, address=PHONE):
    site.save(phone_address=address)
    client = site.fixture("phone")
    cookie, _ = phone_login(client)
    return client.get(path, headers=cookie)


def on_laptop_with_phone_on(site, path):
    site.save(phone_address=PHONE)
    client = site.fixture("laptop")
    log_in(client)
    return client.get(path)


def own_picture(site, content=b"\xff\xd8\xff made-up picture"):
    folder = site.data / background.FOLDER
    folder.mkdir()
    (folder / "own.jpg").write_bytes(content)
    (folder / "own.txt").write_text("Photo by Alex Example\n", encoding="utf-8")


def finished_setup(site):
    site.sql("INSERT INTO welcome (id, reached, finished_on) VALUES (1, 11, '2026-10-01T12:00:00+00:00')")


def browsers(site):
    add = "INSERT INTO paired_browsers (name, key_hash, plugin, version, last_used, added_on) VALUES (?, ?, ?, ?, ?, ?)"
    on = "2026-10-02T12:00:00+00:00"
    site.sql(add, "Laptop Chrome", "hash-1", "chrome-extension://" + "a" * 32, "0.3.0", on, on)
    site.sql(add, "Desk Chrome", "hash-2", None, None, None, on)
    site.sql(add, "Spare Chrome", "hash-3", "chrome-extension://" + "p" * 32, None, None, on)
    fill = (
        "INSERT INTO fills (job_id, address, started_on, toolbar, browser, state, files) VALUES (?, ?, ?, ?, ?, ?, ?)"
    )
    job = add_job(site.conn, "Robotics Intern")
    site.sql(fill, job, "https://jobs.example/1", on, 0, "Laptop Chrome", "filled", '["resume"]')
    site.sql(fill, job, "https://jobs.example/1", on, 1, None, "waiting", None)


# The main Settings page


@scenario
def settings_plain(site):
    return site.get("/settings")


@scenario
def settings_full(site):
    lists = [{"url": LIST, "level": "intern"}, {"url": LIST.replace("Summer2027", "New-Grad"), "level": "new grad"}]
    sources = {"simplify_lists": lists, "extra_boards": ["greenhouse:acme", "lever:globex"], "phonebook_lists": [LIST]}
    site.save(
        sources=sources | {"hacker_news": True, "feeds": ["remoteok", "usajobs"]},
        ai={"evaluator": GEMMA | {"thinking": "high", "context": 8192}, "writer": GEMMA},
        scoring={"automatic": True, "minutes_per_day": 90, "ready_threshold": 80, "extra_skills": ["MuJoCo"]},
        export={"folder": str(site.tmp / "out"), "every_days": 7},
        collect_every_hours=6,
        gmail_read_all=True,
        fills_per_day=0,
    )
    for board in ("ashby:initech", "greenhouse:hooli"):
        site.sql("INSERT INTO sources (name, stopped_on) VALUES (?, '2026-10-01')", board)
    site.sql("INSERT INTO gmail_sync (id, connected_on) VALUES (1, '2026-11-04T12:00:00+00:00')")
    browsers(site)
    finished_setup(site)
    own_picture(site)
    return site.get("/settings")


@scenario
def settings_cloud_scorer_and_every_feed_off(site):
    sources = {"simplify_lists": [], "hacker_news": False, "feeds": []}
    site.save(ai={"evaluator": CLOUD}, scoring={"cloud_ok": SCORING, "automatic": False}, sources=sources)
    return site.get("/settings")


@scenario
def settings_refused_save(site):
    return site.post("/settings", **settings_boxes(requests_per_second="9", hacker_news="off", keywords="typed words"))


@scenario
def settings_after_a_save(site):
    return site.post("/settings", **settings_boxes())


@scenario
def settings_damaged_file(site):
    return damaged(site, "/settings")


@scenario
def settings_without_Pillow(site):
    site.patch.setattr(background, "Image", None)
    # the app's memory of the answer is per data folder, and a later test can get an earlier one's folder name
    site.patch.setattr(background, "_seen", {})
    return site.get("/settings")


@scenario
def settings_own_picture_broken(site):
    own_picture(site, b"not a picture")
    return site.get("/settings")


@scenario
def settings_many_toolbar_fills(site):
    site.patch.setattr(main.fills, "toolbar_heavy", lambda *args: True)
    return site.get("/settings")


@scenario
def settings_through_the_phone(site):
    return through_phone(site, "/settings")


def looked(word, site):
    return site.get(f"/settings?look={word}")


for word in ("changed", "uploaded", "refused", "busy", "failed", "partly", "missing", "removed", "left"):
    SCENARIOS[f"settings look {word}"] = partial(looked, word)


# Writer


def writer(site, path="/settings/writer", **ai):
    site.save(ai=ai)
    return site.get(path)


@scenario
def writer_nothing_chosen_and_no_Ollama(site):
    site.patch.setattr(ollama, "installed", lambda role: [])
    return site.get("/settings/writer")


@scenario
def writer_nothing_chosen(site):
    return site.get("/settings/writer")


@scenario
def writer_local_that_differs_from_the_scorer(site):
    return writer(site, writer={"service": "ollama", "model": DOWNLOADED[1], "thinking": "medium", "context": 4096})


@scenario
def writer_anthropic_without_its_key(site):
    return writer(site, writer=CLAUDE)


@scenario
def writer_openai_with_keys_saved(site):
    keys("anthropic", "openai")
    return writer(site, writer=GPT)


@scenario
def writer_own_address_without_prices(site):
    keys(llm.own_key_name(A))
    return writer(site, writer=own(A, key_name=llm.own_key_name(A)))


@scenario
def writer_for_a_council_member(site):
    return writer(site, "/settings/writer?member=truth", truth=own(A, price_input=1, price_output=2))


@scenario
def writer_keychain_unreadable(site):
    locked(site)
    return writer(site, writer=CLAUDE)


@scenario
def writer_test_passed(site):
    site.patch.setattr(llm, "check", lambda role: (True, "The model answers."))
    site.save(ai={"writer": GEMMA})
    return site.post("/settings/writer/test")


@scenario
def writer_test_failed(site):
    site.patch.setattr(llm, "check", lambda role: (False, "The model can't be reached."))
    site.save(ai={"writer": GEMMA})
    return site.post("/settings/writer/test")


@scenario
def writer_refused_own_address(site):
    typed = {"address": A, "model": "my-model", "thinking": "low", "needs_key": "on", "price_input": "1"}
    return site.post("/settings/writer", kind="own", **typed)


@scenario
def writer_refused_limits(site):
    return site.post("/settings/limits", daily="lots", monthly="9999", one_page="off")


@scenario
def writer_damaged_file(site):
    return damaged(site, "/settings/writer")


# Council


def added(site, count):
    members = [
        {"id": f"x{number}", "name": f"Recruiter {number}", "letters": number == 1, "role": GEMMA}
        for number in range(1, count + 1)
    ]
    site.save(ai={"extra": members})
    (site.data / "skills").mkdir()
    for member in members:
        (site.data / "skills" / f"{member['id']}.md").write_text("Made-up instructions.\n", encoding="utf-8")


@scenario
def council_default(site):
    return site.get("/settings/council")


@scenario
def council_one_added_member(site):
    added(site, 1)
    return site.get("/settings/council")


@scenario
def council_three_added_members(site):
    added(site, 3)
    site.save(council={"rounds": 5, "turns": 0, "automatic": False, "any_time": True, "daily_jobs": 7})
    return site.get("/settings/council")


@scenario
def council_writer_and_checker_alike_and_unlike_the_scorer(site):
    other = {"service": "ollama", "model": DOWNLOADED[1]}
    site.save(ai={"writer": other, "truth": other})
    return site.get("/settings/council")


@scenario
def council_paid_preset_without_keys(site):
    return site.post("/settings/council/preset", preset="recommended")


@scenario
def council_refused_automatic(site):
    site.post("/settings/council/preset", preset="recommended")
    typed = {"rounds": "2", "turns": "1", "daily_jobs": "9", "start": "21:00", "end": "07:00", "automatic": "on"}
    return site.post("/settings/council", **typed)


@scenario
def council_refused_member(site):
    return site.post("/settings/council/members", name="Recruiter", instructions="")


@scenario
def council_damaged_file(site):
    return damaged(site, "/settings/council")


# Scoring model


def scorer(site, role):
    site.save(ai={"evaluator": role}, scoring={"cloud_ok": role["address"]})
    return site.get("/settings/scoring-model")


@scenario
def scoring_model_local(site):
    return site.get("/settings/scoring-model")


@scenario
def scoring_model_own_address_with_its_key(site):
    keys(llm.scoring_key_name(SCORING))
    return scorer(site, CLOUD | {"key_name": llm.scoring_key_name(SCORING), "price_input": 1, "price_output": 2})


@scenario
def scoring_model_anthropic(site):
    keys("anthropic")
    return scorer(site, CLAUDE | {"thinking": "off", "address": "https://api.anthropic.com"})


@scenario
def scoring_model_openai(site):
    return scorer(site, GPT)


@scenario
def scoring_model_preset(site):
    return site.get("/settings/scoring-model?preset=groq")


@scenario
def scoring_model_keychain_unreadable(site):
    locked(site)
    return scorer(site, CLOUD)


@scenario
def scoring_model_refused_without_the_tick(site):
    return site.post("/settings/scoring-model/own", address=SCORING, model="my-model", needs_key="on")


@scenario
def scoring_model_test_failed(site):
    site.patch.setattr(llm, "check", lambda role: (False, "The model can't be reached."))
    return site.post("/settings/scoring-model/test")


@scenario
def scoring_model_damaged_file(site):
    return damaged(site, "/settings/scoring-model")


# Gmail


def connected(site, address=(MAILBOX, None)):
    keys(CLIENT_ID, CLIENT_SECRET, REFRESH)
    site.patch.setattr(gmail_settings, "_address", lambda *args: address)


@scenario
def gmail_without_a_client(site):
    return site.get("/settings/gmail")


@scenario
def gmail_client_saved(site):
    keys(CLIENT_ID, CLIENT_SECRET)
    return site.get("/settings/gmail")


@scenario
def gmail_connected(site):
    connected(site)
    site.sql(
        "INSERT INTO gmail_sync (id, connected_on, last_sync_on, last_result) VALUES (1, ?, ?, 'Read 2 new e-mails.')",
        "2026-11-04T12:00:00+00:00",
        "2026-11-05T12:00:00+00:00",
    )
    site.app.state.mailer.period_notice = "Read 2 new e-mails from 2026-10-01 to 2026-10-31."
    return site.get("/settings/gmail")


@scenario
def gmail_connected_with_errors(site):
    connected(site, (None, "Google did not answer."))
    site.sql(
        "INSERT INTO gmail_sync (id, last_sync_on, last_result) VALUES (1, ?, 'Google did not answer.')",
        "2026-11-05T12:00:00+00:00",
    )
    site.app.state.mailer.notice = "A Gmail sync is running in another dashboard."
    site.app.state.mailer.period_notice = "The period could not be read."
    return site.get("/settings/gmail")


@scenario
def gmail_refused_client(site):
    return site.post("/settings/gmail/client", client_id="made-up", client_secret=PRETEND)


@scenario
def gmail_keychain_unreadable(site):
    locked(site)
    return site.get("/settings/gmail")


@scenario
def gmail_through_the_phone(site):
    connected(site)
    return through_phone(site, "/settings/gmail")


# Export


def exporting(site, every_days, folder=True):
    site.save(export={"folder": str(site.tmp / "out") if folder else "", "every_days": every_days})


def running(site, total):
    exporter = site.app.state.exporter
    site.patch.setattr(exporter, "_thread", object())
    exporter.done, exporter.total = 1, total


@scenario
def export_off(site):
    return site.get("/settings/export")


@scenario
def export_scheduled_without_a_folder(site):
    exporting(site, 7, folder=False)
    return site.get("/settings/export")


@scenario
def export_scheduled_before_the_first_run(site):
    exporting(site, 1)
    return site.get("/settings/export")


@scenario
def export_scheduled_with_a_last_run(site):
    exporting(site, 7)
    site.sql(
        "INSERT INTO export_runs (id, tried_on, last_result) VALUES (1, ?, '2 new folders, 3 files added')",
        "2026-11-01T12:00:00+00:00",
    )
    return site.get("/settings/export")


@scenario
def export_running(site):
    running(site, 3)
    return site.get("/settings/export")


@scenario
def export_status_while_running(site):
    running(site, 3)
    return site.get("/settings/export/status")


@scenario
def export_status_while_starting(site):
    running(site, 0)
    return site.get("/settings/export/status")


@scenario
def export_status_with_problems(site):
    site.app.state.exporter.notice = "1 new folder"
    site.app.state.exporter.problems = ["Acme, Robotics Intern: a made-up problem."]
    return site.get("/settings/export/status")


@scenario
def export_refused_without_the_tick(site):
    exporting(site, 0)
    return site.post("/settings/export/schedule", every_days="7")


@scenario
def export_damaged_file(site):
    return damaged(site, "/settings/export")


@scenario
def export_through_the_phone(site):
    exporting(site, 7)
    return through_phone(site, "/settings/export")


# Phone


@scenario
def phone_off(site):
    return site.get("/settings/phone")


@scenario
def phone_on(site):
    return on_laptop_with_phone_on(site, "/settings/phone")


@scenario
def phone_saved_but_not_restarted(site):
    site.save(phone_address=PHONE)
    return site.get("/settings/phone")


@scenario
def phone_refused_address(site):
    return site.post("/settings/phone", phone_address="http://laptop.example")


@scenario
def phone_damaged_file(site):
    return damaged(site, "/settings/phone")


@scenario
def phone_through_the_phone(site):
    return through_phone(site, "/settings/phone")


@scenario
def phone_through_the_phone_with_none_saved(site):
    return through_phone(site, "/settings/phone", address="")


# Browser plugin


@scenario
def plugin_without_browsers(site):
    return site.get("/settings/plugin")


@scenario
def plugin_with_browsers_and_fills(site):
    browsers(site)
    return site.get("/settings/plugin")


@scenario
def plugin_browser_just_added(site):
    return site.post("/settings/plugin", name="Laptop Chrome")


@scenario
def plugin_refused_name(site):
    return site.post("/settings/plugin", name="")


# USAJobs key


@scenario
def usajobs_nothing_saved(site):
    return site.get("/settings/usajobs")


@scenario
def usajobs_both_saved(site):
    keys(usajobs.KEY, usajobs.EMAIL)
    return site.get("/settings/usajobs")


@scenario
def usajobs_only_the_key_saved(site):
    keys(usajobs.KEY)
    return site.get("/settings/usajobs")


@scenario
def usajobs_refused(site):
    return site.post("/settings/usajobs", key="", email="")


@scenario
def usajobs_keychain_unreadable(site):
    locked(site)
    return site.get("/settings/usajobs")


# Saved keys


def some_keys(site):
    """One key in use by the Writer, and one of every other kind of line, not in use."""
    site.save(
        ai={"writer": own(A, key_name=llm.own_key_name(A))},
        saved_keys={"writer": [llm.where(B)], "scoring": [llm.where(SCORING)]},
    )
    keys(llm.own_key_name(A), llm.own_key_name(B), llm.scoring_key_name(SCORING), llm.SHARED_KEY)
    keys(key_list.FIRST_SCORING_KEY, key_list.host_key_name("scoring.example.net"))


@scenario
def saved_keys_none(site):
    return site.get("/settings/saved-keys")


@scenario
def saved_keys_some(site):
    some_keys(site)
    return site.get("/settings/saved-keys")


@scenario
def saved_keys_refused_while_in_use(site):
    some_keys(site)
    return site.post("/settings/saved-keys/remove", kind="writer", place=llm.where(A))


@scenario
def saved_keys_keychain_unreadable(site):
    locked(site)
    return site.get("/settings/saved-keys")


@scenario
def saved_keys_damaged_file(site):
    return damaged(site, "/settings/saved-keys")


# Setup


@scenario
def setup_checklist(site):
    return site.get("/setup")


@scenario
def setup_checklist_finished(site):
    finished_setup(site)
    return site.get("/setup")


@scenario
def setup_resume(site):
    return site.get("/setup/resume")


@scenario
def setup_resume_too_big(site):
    return site.get(f"/setup/resume?{setup_flow.TOO_BIG}=1")


@scenario
def setup_resume_refused(site):
    return site.post(setup_flow.SAVE_RESUME, latex="")


@scenario
def setup_jobs(site):
    return site.get("/setup/jobs")


@scenario
def setup_jobs_refused(site):
    return site.post("/setup/jobs", go="next", keywords="", simplify_categories="")


@scenario
def setup_scoring_local(site):
    return site.get("/setup/scoring")


@scenario
def setup_scoring_cloud(site):
    site.save(ai={"evaluator": CLOUD}, scoring={"cloud_ok": SCORING})
    return site.get("/setup/scoring")


@scenario
def setup_extras(site):
    return site.get("/setup/extras")


@scenario
def setup_done(site):
    return site.get("/setup/done")


# Welcome (About you)


def welcomed(step, site):
    values = {
        "contact": {"full_name": "Alex Example", "email": MAILBOX, "city": "Springfield"},
        "availability": {"remote": True, "locations": "Austin, TX"},
        "work": {"authorized_us": "yes", "status": "citizen"},
        "salary": {"minimum": "50000", "per": "year", "currency": "USD"},
    }
    questionnaire.save(site.conn, questionnaire.check(values))
    return site.get(f"/welcome/{step}")


for step in range(1, 7):
    SCENARIOS[f"welcome {step}"] = partial(welcomed, step)


@scenario
def welcome_refused(site):
    return site.post("/welcome/1", go="next", **{"contact.email": "not an address"})


@scenario
def welcome_in_Settings_after_the_setup(site):
    finished_setup(site)
    return welcomed(2, site)


# The contract


def scrubbed(html, folder):
    """The page with this run's folder, today's date and a new browser's one-time key replaced, so it reads the same
    in any run, on any day and machine."""
    for found, mark in ((str(folder), "folder"), (date.today().isoformat(), "date")):
        html = html.replace(found, f"&lt;{mark}&gt;")
    return re.sub(r'(<code id="key"[^>]*>)[^<]+', r"\1&lt;key&gt;", html)


def test_run_dependent_text_is_scrubbed(tmp_path):
    html = f'<main><p class="error">{tmp_path}/data</p><form><input name="end" value="{date.today()}"></form></main>'
    page = read_page(scrubbed(html, tmp_path))
    assert page["warnings"] == ["<folder>/data"]
    assert page["forms"][0]["sends"] == {"end": "<date>"}


@pytest.mark.parametrize("name", SCENARIOS)
def test_a_settings_page_keeps_its_contract(name, site):
    reply = SCENARIOS[name](site)
    assert reply.status_code in (200, 400) and reply.url.path != "/login"
    page = read_page(scrubbed(reply.text, site.tmp))
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    if os.environ.get("RECORD_SETTINGS_CONTRACT") == "1":
        baseline[name] = page
        compact = partial(json.dumps, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        states = ",\n".join(f"{compact(state)}:{compact(baseline[state])}" for state in sorted(baseline))
        BASELINE.write_text("{\n" + states + "\n}\n", encoding="utf-8")  # one line per page state
    assert lost(baseline[name], page) == []


def test_every_scenario_has_a_baseline_and_every_baseline_a_scenario():
    assert set(json.loads(BASELINE.read_text(encoding="utf-8"))) == set(SCENARIOS)
