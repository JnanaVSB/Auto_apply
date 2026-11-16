"""What goes out to a form (Phase 7): the form as the browser shows it is compared field by field with the saved read,
and only your own answers to what passed go in the pack. A value never comes from the page, except a choice's spelling,
taken only once it has matched yours (case, spacing and plain punctuation aside) and is the only one that does, so the
compare can only remove lines. It holds no database, ticket or clock."""

import unicodedata
from collections import Counter
from dataclasses import replace
from pathlib import Path

from app.questionnaire import loosely
from app.submit import FIELD_KINDS, Choice, Drawn, Field, distinct, lever, match

MAX_KEY = 1_000  # characters
MAX_CHANGES = 100
MAX_SHOWN = 100  # characters of what only a page says
GONE, ADDED, UNCHECKED = "the plugin didn't see this on the form", "new on the form", "wasn't checked"
FILE_UNCHECKED = "the app only checked that it's a file box"
CHOICES_UNCHECKED = "its choices weren't checked"
REWORDED = "question changed: answer it yourself"
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})  # curly quote marks, as straight ones
SENT_NOTES = {FILE_UNCHECKED, CHOICES_UNCHECKED}
ALIKE = "two choices look the same, so pick yours on the form"
UNSENT = {  # why an answer of yours that passed still couldn't go, by the saved kind
    "file": "the PDF on file changed since you said yes",
    "consent": "your answer isn't a tick, so nothing was set",
}
# Each check of a saved field against the drawn one with the same key, and what is said if it fails. The key is the
# site's own name for the question, so the guessed words and required mark aren't checked (but see _same_words, and
# _words for your answers and ticks), nor are help, file types, the form's part and choices' values: they aren't
# reliably drawn, and a value is the site's own code
CHECKS = {
    "kind": (lambda saved, drawn: _same_kind(saved, drawn), "the kind of box changed"),
    "choices": (lambda saved, drawn: _choices(saved) == _choices(drawn), "its choices changed"),
    "words": (lambda saved, drawn: _same_words(saved, drawn), REWORDED),
}


def fields_from(items: list) -> tuple[Field, ...]:
    """The fields a browser says the form shows, hostile until checked: anything wrong raises ValueError for the whole
    list. Built as Fields, so their limits apply; hidden ones are dropped, and a repeated key keeps the first."""
    fields = [_drawn_field(item) for item in items]
    return distinct([found for found in fields if found.kind != "hidden"])[0]


def compare(
    lines: tuple[match.Line, ...], fields: tuple[Field, ...], board: Drawn
) -> tuple[list[tuple[match.Line, Field]], list[dict]]:
    """The lines whose saved field passed, each with its drawn field (given the saved choices if drawn without any),
    and what to tell you about the rest: each difference as {"question", "what"}. Any saved field that fails is left for
    you, that field alone."""
    shown = {found.key: found for found in fields}
    passed, changes = [], []
    for line in lines:
        saved = line.field
        if saved.kind == "hidden":
            continue
        found = shown.get(saved.key)
        if found is None:
            undrawn = saved.key in board.undrawn or saved.key.startswith(board.undrawn_starts)
            changes.append(_change(saved, UNCHECKED if undrawn else GONE))
            continue
        unseen = (
            board.hidden_choices
            and saved.kind in ("single", "multi")
            and found.kind in ("single", "multi")
            and not found.choices
        )
        as_seen = replace(found, choices=saved.choices) if unseen else found
        names = ("kind",) if saved.kind in ("file", "consent") else CHECKS
        wrong = [CHECKS[name][1] for name in names if not CHECKS[name][0](saved, found if name == "kind" else as_seen)]
        # your answer, a remembered consent or any tick answers the question as worded (a file box: its button's words)
        answered = saved.kind == "consent" or (line.source in (match.MINE, match.REMEMBERED) and saved.kind != "file")
        if answered and REWORDED not in wrong and _words(saved.label) != _words(found.label):
            wrong.append(REWORDED)
        changes += [_change(saved, what) for what in wrong]
        if wrong:
            continue
        passed.append((line, as_seen))
        if saved.kind == "file" or unseen:
            changes.append(_change(saved, FILE_UNCHECKED if saved.kind == "file" else CHOICES_UNCHECKED))
        if line.status == "fill" and saved.kind in ("single", "multi") and _labels(line, as_seen) is None:
            changes.append(_change(saved, ALIKE))
    saved_keys = {line.field.key for line in lines}
    changes += [
        {"question": _page_says(found.label), "what": UNCHECKED if found.key in board.unlisted else ADDED}
        for found in fields
        if found.key not in saved_keys
    ]
    return passed, changes


def pack(
    passed: list[tuple[match.Line, Field]], documents: dict[str, tuple[str, Path] | None]
) -> tuple[list[dict], list[dict]]:
    """What goes to the browser: only what passed and is yours to fill, and a PDF only by its slot, never its path.
    `documents` is record.documents(). Then a change for each file or consent of yours that couldn't go; a choice that
    can't be told apart was said by the compare."""
    sent, unsent = [], []
    for line, found in passed:
        saved = line.field
        value = _value(line, found, documents) if line.status == "fill" else None
        if value is not None:
            sent.append({"key": saved.key, "kind": saved.kind, "value": value})
        elif saved.kind == "file" and line.note in match.NO_PDF.values():
            unsent.append(_change(saved, line.note))
        elif line.status == "fill" and saved.kind in UNSENT:
            unsent.append(_change(saved, UNSENT[saved.kind]))
    return sent, unsent


def not_sent(lines: tuple[match.Line, ...], changes: list[dict]) -> list[dict]:
    """The changes about answers of yours (lines to fill) that didn't go out; notes on what did go are left out."""
    asked = {line.field.label for line in lines if line.status == "fill"}
    return [change for change in changes if change["question"] in asked and change["what"] not in SENT_NOTES]


def _drawn_field(item: object) -> Field:
    if not isinstance(item, dict):
        raise ValueError("not an object")
    key, label, kind, required = (item.get(name) for name in ("key", "label", "kind", "required"))
    choices, accept = item.get("choices", []), item.get("accept", [])
    if not (isinstance(key, str) and 1 <= len(key) <= MAX_KEY and isinstance(label, str)):
        raise ValueError("a bad key or label")
    if not (isinstance(kind, str) and kind in FIELD_KINDS and isinstance(required, bool)):
        raise ValueError("a bad kind or required mark")
    if not (isinstance(choices, list) and all(map(_is_choice, choices))):
        raise ValueError("bad choices")
    if not (isinstance(accept, list) and all(isinstance(text, str) for text in accept)):
        raise ValueError("bad file types")
    return Field(
        key,
        label,
        kind,
        required,
        "drawn",
        choices=tuple(Choice(c["label"], c["value"]) for c in choices),
        accept=accept,
    )


def _is_choice(item: object) -> bool:
    return isinstance(item, dict) and isinstance(item.get("label"), str) and isinstance(item.get("value"), str)


def _same_kind(saved: Field, drawn: Field) -> bool:
    """The same kind, or the same thing drawn another way: a multi-select as a drop-down (no choices drawn), a consent
    as a lone tick box."""
    if saved.kind == "multi":
        return drawn.kind == "multi" or (drawn.kind == "single" and not drawn.choices)
    if saved.kind == "consent":
        return drawn.kind == "consent" or (drawn.kind == "multi" and len(drawn.choices) <= 1)
    return saved.kind == drawn.kind


def _same_words(saved: Field, drawn: Field) -> bool:
    """Always, unless the key is only the question's place in its card (Lever's), which a question added above it takes
    over: then the words must be the same once loosened, a required mark at the end aside, as one word can flip them."""
    if not lever.CARD_INPUT.fullmatch(saved.key):
        return True
    said, shown = (loosely(found.label).rstrip(" *✱") for found in (saved, drawn))
    return said == shown


def _words(label: str) -> str:
    """A question's words as your answer or tick must find them again: capitals, runs of spaces, accent and quote-mark
    spelling and a required mark at the end aside. Any other character counts, as one can flip what an answer says:
    "not able" isn't "notable", "café" isn't "cafe", nor "18" "< 18"."""
    words = " ".join(unicodedata.normalize("NFC", label).translate(QUOTES).casefold().split())
    return words[:-1].rstrip() if words.endswith(("*", "✱")) else words


def _choices(found: Field) -> Counter[str]:
    return Counter(loosely(choice.label) for choice in found.choices)


def _labels(line: match.Line, found: Field) -> list[str] | None:
    """The chosen labels as drawn; None unless each one is exactly one drawn choice."""
    labels = []
    for value in line.value:
        alike = match.named(found, line.field.labels[value], own=False)
        if len(alike) != 1:
            return None
        labels.append(alike[0].label)
    return labels


def _change(found: Field, what: str) -> dict:
    return {"question": found.label, "what": what}


def _page_says(label: str) -> str:
    """Words only the page gave, shown as its own: no invisible format characters, cut, and in quotes."""
    words = "".join(character for character in label if unicodedata.category(character) != "Cf")
    return f'The form shows "{words[:MAX_SHOWN]}{"…" if len(words) > MAX_SHOWN else ""}"'


def counted(changes: list[dict]) -> dict:
    """What the plugin's panel is sent about a list: how many, and the first few."""
    return {"count": len(changes), "shown": at_most(changes)}


def at_most(changes: list[dict]) -> list[dict]:
    """The first MAX_CHANGES, then how many more, so the list never looks complete when it isn't."""
    if len(changes) <= MAX_CHANGES:
        return changes
    return [*changes[:MAX_CHANGES], {"question": f"{len(changes) - MAX_CHANGES:,} more", "what": "not shown here"}]


def _value(
    line: match.Line, found: Field, documents: dict[str, tuple[str, Path] | None]
) -> str | list[str] | dict[str, str] | None:
    """The line's value as it goes out, None if it can't go; a choice by its label as drawn, and only one that can be
    told from the others."""
    saved = line.field
    if saved.kind == "file":
        slots = [slot for slot, document in documents.items() if document and str(document[1]) == line.value]
        return {"slot": slots[0]} if slots else None
    if saved.kind == "consent":
        return match.TICKED if line.value == match.TICKED else None
    if saved.kind not in ("single", "multi"):
        return line.value
    labels = _labels(line, found)
    return labels[0] if labels and saved.kind == "single" else labels
