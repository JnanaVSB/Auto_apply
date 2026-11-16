"""The compare and the pack: what the browser says the form shows, field by field against the saved read, and what
goes out. Made-up forms only."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_submit_lever import PAGE as LEVER_PAGE

from app.submit import Choice, Field, Form, ashby, compare, greenhouse, lever, match

# What the browser says the form shows


GONE, NEW = "the plugin didn't see this on the form", "new on the form"
KIND = "the kind of box changed"
CHOICES, CHOICES_UNCHECKED = "its choices changed", "its choices weren't checked"
FILE_UNCHECKED, UNCHECKED = "the app only checked that it's a file box", "wasn't checked"
RESUME_PDF = "/fake/folder/resume-v3.pdf"
DOCUMENTS = {"resume": ("Resume v3", Path(RESUME_PDF)), "cover_letter": None}
GOOD_BOX = {"key": "email", "label": "Email", "kind": "text", "required": True}


def box(key, label, kind="text", required=False, **rest):
    return {"key": key, "label": label, "kind": kind, "required": required} | rest


def offered(*labels):
    return [{"label": label, "value": f"site-{number}"} for number, label in enumerate(labels)]


def lines_of(form, values):
    """A line for each field: filled with `values[key]`, else empty, and a hidden one hidden."""
    return tuple(
        match.Line(field, "hidden") if field.kind == "hidden"
        else match.Line(field, "fill", values[field.key]) if field.key in values
        else match.Line(field, "empty")
        for field in form.fields
    )  # fmt: skip


def compared(lines, boxes, board=lever.DRAWN):
    return compare.compare(lines, compare.fields_from(boxes), board)


def keys(passed):
    return [line.field.key for line, _ in passed]


def said(changes):
    return {change["question"]: change["what"] for change in changes}


# Greenhouse, as the plan's "Real forms read early" found it: the app's read, then what the browser draws
GREENHOUSE_REPLY = {
    "questions": [
        {"label": "First Name", "required": True, "fields": [{"name": "first_name", "type": "input_text"}]},
        {"label": "Email", "required": True, "fields": [{"name": "email", "type": "input_text"}]},
        {"label": "Resume/CV", "required": True, "fields": [
            {"name": "resume", "type": "input_file"}, {"name": "resume_text", "type": "textarea"},
        ]},
        {"label": "Need sponsorship?", "required": True, "fields": [
            {"name": "question_1", "type": "multi_value_single_select",
             "values": [{"label": "Yes", "value": 1}, {"label": "No", "value": 0}]},
        ]},
    ],
    "compliance": [{"questions": [{"label": "Race", "required": False, "fields": [
        {"name": "race", "type": "multi_value_single_select", "values": [{"label": "Decline", "value": 9}]},
    ]}]}],
    "demographic_questions": {"questions": [
        {"id": 7, "label": "Pronouns", "type": "multi_value_single_select",
         "answer_options": [{"id": 1, "label": "He"}]},
    ]},
    "data_compliance": [{"type": "gdpr", "requires_consent": True}],
    "education": "education_optional",
}  # fmt: skip
GREENHOUSE_DRAWN = [
    box("first_name", "First Name*", required=True),
    box("email", "Email*", required=True),
    box("resume", "Attach", "file"),
    box("country", "Country*", "single", True),
    box("question_1", "Need sponsorship?*", "single", True),
    box("hispanic_ethnicity", "Are you Hispanic or Latino?", "single"),
]
GREENHOUSE_VALUES = {
    "first_name": "Fake", "email": "person@example.com", "resume": RESUME_PDF, "question_1": ("1",), "race": ("9",),
    "demographic_7": ("1",), "data_compliance[gdpr][requires_consent]": "yes", "school": ("1",),
}  # fmt: skip


def test_a_greenhouse_form_as_it_is_really_drawn():
    form, _ = greenhouse.parse(GREENHOUSE_REPLY)
    passed, changes = compared(lines_of(form, GREENHOUSE_VALUES), GREENHOUSE_DRAWN, greenhouse.DRAWN)
    assert keys(passed) == ["first_name", "email", "resume", "question_1"]
    assert compare.pack(passed, DOCUMENTS)[0] == [
        {"key": "first_name", "kind": "text", "value": "Fake"},
        {"key": "email", "kind": "text", "value": "person@example.com"},
        {"key": "resume", "kind": "file", "value": {"slot": "resume"}},
        {"key": "question_1", "kind": "single", "value": "Yes"},
    ]
    assert said(changes) == {
        "Resume/CV": FILE_UNCHECKED,
        "Need sponsorship?": CHOICES_UNCHECKED,
        "Race": UNCHECKED,
        "Pronouns": UNCHECKED,
        "Consent to the privacy notice (GDPR)": UNCHECKED,
        "School": UNCHECKED,
        "Degree": UNCHECKED,
        "Discipline": UNCHECKED,
        'The form shows "Country*"': UNCHECKED,  # as the page words it, like anything the saved read doesn't have
        'The form shows "Are you Hispanic or Latino?"': UNCHECKED,
    }


def test_greenhouse_s_undrawn_fields_don_t_count_as_a_match():
    form, _ = greenhouse.parse(GREENHOUSE_REPLY)
    drawn_only_unlisted = [box("country", "Country*", "single", True)]
    passed, changes = compared(lines_of(form, GREENHOUSE_VALUES), drawn_only_unlisted, greenhouse.DRAWN)
    assert passed == []
    assert said(changes)["First Name"] == GONE and said(changes)["Race"] == UNCHECKED


def test_a_lever_form_as_it_is_really_drawn():
    form, _ = lever.parse(LEVER_PAGE)
    values = {
        "resume": RESUME_PDF, "name": "Fake Person", "email": "person@example.com",
        "urls[LinkedIn]": "https://linkedin.example/fake", "cards[c-1][field2]": ("Yes",),
        "cards[c-1][field3]": ("Robotics", "Search"),
    }  # fmt: skip
    boxes = [
        box("resume", "Resume/CV ✱", "file"),
        box("name", "Full name ✱", required=True),
        box("email", "Email ✱", required=True),
        box("urls[LinkedIn]", "LinkedIn URL"),
        box("cards[c-1][field2]", "Need sponsorship?", "single", True, choices=offered("Yes", "No")),
        box("cards[c-1][field3]", "Which teams?", "multi", choices=offered("Robotics", "Search")),
    ]
    passed, changes = compared(lines_of(form, values), boxes)
    assert compare.pack(passed, DOCUMENTS)[0] == [
        {"key": "resume", "kind": "file", "value": {"slot": "resume"}},
        {"key": "name", "kind": "text", "value": "Fake Person"},
        {"key": "email", "kind": "text", "value": "person@example.com"},
        {"key": "urls[LinkedIn]", "kind": "text", "value": "https://linkedin.example/fake"},
        {"key": "cards[c-1][field2]", "kind": "single", "value": "Yes"},
        {"key": "cards[c-1][field3]", "kind": "multi", "value": ["Robotics", "Search"]},
    ]
    assert said(changes)["Resume/CV"] == FILE_UNCHECKED
    assert said(changes)["Phone"] == GONE  # Lever draws everything it has
    assert "selectedLocation" not in said(changes) and "origin" not in said(changes)  # hidden: never looked at


def test_an_ashby_form_as_it_is_really_drawn():
    form = Form((
        Field("_systemfield_name", "Name", "text", True, "standard"),
        Field("_systemfield_resume", "Resume", "file", True, "standard"),
    ))  # fmt: skip
    boxes = [box("_systemfield_name", "Name*", required=True), box("_systemfield_resume", "Upload File", "file")]
    values = {"_systemfield_name": "Fake Person", "_systemfield_resume": RESUME_PDF}
    passed, changes = compared(lines_of(form, values), boxes, ashby.DRAWN)
    assert keys(passed) == ["_systemfield_name", "_systemfield_resume"]
    assert said(changes) == {"Resume": FILE_UNCHECKED}


# One field at a time

FOUR = Form((
    Field("name", "Full name", "text", True, "standard"),
    Field("why", "Why Acme?", "long_text", False, "company"),
    Field("sponsor", "Need sponsorship?", "single", True, "company", choices=(Choice("Yes", "1"), Choice("No", "0"))),
    Field("teams", "Which teams?", "multi", False, "company", choices=(Choice("Robotics", "r"), Choice("Search", "s"))),
))  # fmt: skip
FOUR_VALUES = {"name": "Fake Person", "why": "Fake words", "sponsor": ("0",), "teams": ("s",)}
FOUR_DRAWN = {
    "name": box("name", "Full name", required=True),
    "why": box("why", "Why Acme?", "long_text"),
    "sponsor": box("sponsor", "Need sponsorship?", "single", True, choices=offered("Yes", "No")),
    "teams": box("teams", "Which teams?", "multi", choices=offered("Robotics", "Search")),
}


def test_a_form_that_is_the_same_passes_whole():
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(FOUR_DRAWN.values()))
    assert keys(passed) == list(FOUR_DRAWN) and changes == []
    assert compare.pack(passed, {})[0] == [
        {"key": "name", "kind": "text", "value": "Fake Person"},
        {"key": "why", "kind": "long_text", "value": "Fake words"},
        {"key": "sponsor", "kind": "single", "value": "No"},
        {"key": "teams", "kind": "multi", "value": ["Search"]},
    ]


@pytest.mark.parametrize(
    ("key", "change", "question", "what"),
    [
        ("why", {"kind": "text"}, "Why Acme?", KIND),
        ("sponsor", {"choices": offered("Yes", "No", "Maybe")}, "Need sponsorship?", CHOICES),
        ("sponsor", {"choices": offered("Yes")}, "Need sponsorship?", CHOICES),
    ],
)
def test_one_difference_leaves_out_that_field_alone(key, change, question, what):
    boxes = FOUR_DRAWN | {key: FOUR_DRAWN[key] | change}
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()))
    assert keys(passed) == [name for name in FOUR_DRAWN if name != key]
    assert changes == [{"question": question, "what": what}]


def test_a_field_gone_from_the_form_leaves_out_that_field_alone():
    boxes = [item for name, item in FOUR_DRAWN.items() if name != "why"]
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), boxes)
    assert keys(passed) == ["name", "sponsor", "teams"]
    assert changes == [{"question": "Why Acme?", "what": GONE}]


def form_shows(words):
    return f'The form shows "{words}"'


@pytest.mark.parametrize(
    ("label", "words"),
    [
        ("Your plugin key expired", "Your plugin key expired"),
        ("x" * 100, "x" * 100),
        ("x" * 101, "x" * 100 + "…"),
        ("\u202eGo to\u202c evil.example", "Go to evil.example"),
        ("Zero\u200bwidth", "Zerowidth"),
        ("\u200b" + "x" * 100, "x" * 100),
    ],
)
@pytest.mark.parametrize(
    ("key", "board", "what"), [("extra", lever.DRAWN, NEW), ("country", greenhouse.DRAWN, UNCHECKED)]
)
def test_words_only_the_page_gave_are_quoted_cut_and_stripped(label, words, key, board, what):
    _, changes = compared(lines_of(Form(()), {}), [box(key, label)], board)
    assert changes == [{"question": form_shows(words), "what": what}]


def test_a_saved_field_keeps_its_own_label_whole():
    label = "x" * 200
    form = Form((Field("phone", label, "text", True, "standard"),))
    _, changes = compared(lines_of(form, {"phone": "Fake"}), [])
    assert changes == [{"question": label, "what": GONE}]


def test_a_field_added_to_the_form_changes_nothing_else():
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), [*FOUR_DRAWN.values(), box("extra", "Anything else?")])
    assert keys(passed) == list(FOUR_DRAWN)
    assert changes == [{"question": form_shows("Anything else?"), "what": NEW}]


def test_each_difference_of_one_field_is_said():
    boxes = FOUR_DRAWN | {"why": box("why", "Why us?", "text", True)}
    _, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()))
    assert [change["what"] for change in changes] == [KIND]


def test_a_saved_box_that_is_a_file_is_compared_by_key_and_kind_only():
    form = Form((Field("resume", "Resume/CV", "file", True, "standard"),))
    lines = lines_of(form, {"resume": RESUME_PDF})
    assert keys(compared(lines, [box("resume", "Attach", "file")])[0]) == ["resume"]
    passed, changes = compared(lines, [box("resume", "Attach", "text")])
    assert passed == [] and said(changes) == {"Resume/CV": KIND}


def test_a_drawn_box_on_a_saved_hidden_field_is_not_new():
    form = Form((FOUR.fields[0], Field("token", "Token", "hidden", False, "standard")))
    passed, changes = compared(lines_of(form, {"name": "Fake"}), [FOUR_DRAWN["name"], box("token", "Token")])
    assert keys(passed) == ["name"] and changes == []


# Choices


def test_choices_in_another_order_or_capitals_pass():
    boxes = FOUR_DRAWN | {"sponsor": FOUR_DRAWN["sponsor"] | {"choices": offered("NO", "yes")}}
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()))
    assert "sponsor" in keys(passed) and changes == []


def test_the_pack_holds_the_label_as_drawn():
    boxes = FOUR_DRAWN | {
        "sponsor": FOUR_DRAWN["sponsor"] | {"choices": offered("YES", "NO")},
        "teams": FOUR_DRAWN["teams"] | {"choices": offered("robotics", "search")},
    }
    passed, _ = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()))
    values = {item["key"]: item["value"] for item in compare.pack(passed, {})[0]}
    assert (values["sponsor"], values["teams"]) == ("NO", ["search"])


@pytest.mark.parametrize(
    "shown",
    ["Phone*", "Phone ", "Your\xa0phone", "Phone?", "Why do you want this?", "<1 year", "Phone", ""],
)
@pytest.mark.parametrize("required", [True, False])
def test_a_matching_key_passes_whatever_words_and_required_mark_were_guessed(shown, required):
    form = Form((Field("phone", "Phone", "text", True, "standard"),))
    passed, changes = compared(lines_of(form, {"phone": "Fake"}), [box("phone", shown, required=required)])
    assert keys(passed) == ["phone"] and changes == []


WORK = "Are you legally authorised to work in the US?"
SPONSOR = "Will you now or in future require sponsorship?"


def yes_no(key, label):
    return Field(key, label, "single", True, "company", choices=(Choice("Yes", "Yes"), Choice("No", "No")))


@pytest.mark.parametrize("key", ["cards[c-1][field0]", "surveysResponses[s-1][responses][field0]"])
@pytest.mark.parametrize(
    ("shown", "passes"),
    [(WORK, True), (f"{WORK} ✱", True), ("ARE YOU legally  authorised to work in the US *", True), (SPONSOR, False),
     ("", False)],
)  # fmt: skip
def test_a_lever_key_that_is_only_a_place_also_needs_the_question_s_words(key, shown, passes):
    """A question added above another in its card takes that one's key, and Yes/No matches Yes/No."""
    drawn = box(key, shown, "single", True, choices=offered("Yes", "No"))
    passed, changes = compared(lines_of(Form((yes_no(key, WORK),)), {key: ("Yes",)}), [drawn])
    assert (keys(passed) == [key]) is passes
    assert changes == ([] if passes else [{"question": WORK, "what": compare.REWORDED}])


def test_a_moved_lever_drop_down_without_drawn_choices_gets_no_answer_either():
    key = "cards[c-1][field0]"
    saved = Field(key, WORK, "single", True, "company", choices=(Choice("Yes", "Yes"), Choice("No", "No")))
    passed, changes = compared(lines_of(Form((saved,)), {key: ("Yes",)}), [box(key, SPONSOR, "single", True)])
    assert passed == [] and said(changes) == {WORK: compare.REWORDED}


@pytest.mark.parametrize(
    ("saved", "shown"),
    [("Are you a protected veteran?", "Are you not a protected veteran?"), (WORK, WORK.replace("US", "UK")),
     ("Are you 18 or older?", "Are you 21 or older?"), (WORK, WORK.replace("authorised", "authorized"))],
)  # fmt: skip
def test_a_lever_question_with_one_word_changed_gets_no_answer(saved, shown):
    """A "not", another country or another number can flip what Yes means, so only the same words pass."""
    key = "cards[c-1][field0]"
    drawn = box(key, shown, "single", True, choices=offered("Yes", "No"))
    passed, changes = compared(lines_of(Form((yes_no(key, saved),)), {key: ("Yes",)}), [drawn])
    assert passed == [] and changes == [{"question": saved, "what": compare.REWORDED}]


@pytest.mark.parametrize(("key", "board"), [("question_7", greenhouse.DRAWN), ("made-up-ashby-id", ashby.DRAWN)])
def test_a_greenhouse_or_ashby_key_still_passes_on_the_key_alone(key, board):
    drawn = box(key, SPONSOR, "single", True, choices=offered("Yes", "No"))
    passed, changes = compared(lines_of(Form((yes_no(key, WORK),)), {key: ("Yes",)}), [drawn], board)
    assert keys(passed) == [key] and changes == []


# Your answers and ticks answer the question as it was worded: the page must still word it so

ASKED = "Are you able to work in the US?"
BOARDS = [greenhouse.DRAWN, lever.DRAWN, ashby.DRAWN]


def given_by(source, form, values):
    return tuple(replace(line, source=source) for line in lines_of(form, values))


@pytest.mark.parametrize(
    ("saved", "shown"),
    [(ASKED, ASKED), (ASKED, ASKED.upper()), (ASKED, ASKED.replace(" ", "   ")),
     ("Do you own a caf\u00e9?", "Do you own a cafe\u0301?"),
     ("Don't you agree?", "Don’t you agree?"), ("Your “best” paper?", 'Your "best" paper?'),
     (ASKED, f"{ASKED}*"), (ASKED, f"{ASKED} ✱")],
)  # fmt: skip
@pytest.mark.parametrize("board", BOARDS)
def test_your_answer_goes_whatever_the_capitals_spaces_accent_or_quote_spelling_or_required_mark(saved, shown, board):
    form = Form((Field("question_7", saved, "text", True, "company"),))
    lines = given_by(match.MINE, form, {"question_7": "Fake"})
    passed, changes = compared(lines, [box("question_7", shown, required=True)], board)
    assert changes == [] and compare.pack(passed, {})[0] == [{"key": "question_7", "kind": "text", "value": "Fake"}]


@pytest.mark.parametrize(
    ("saved", "shown"),
    [(ASKED, ASKED.replace("US", "UK")), (ASKED, ASKED.replace("you", "you not")), (ASKED, ASKED.rstrip("?")),
     ("Are you 18?", "Are you < 18?"), ("Are you 18?", "Are you 21?"),
     ("Are you not able to relocate?", "Are you notable to relocate?"),
     ("Do you own a caf\u00e9?", "Do you own a cafe?"),
     (ASKED, f"{ASKED} (required)"), (ASKED, "")],
)  # fmt: skip
@pytest.mark.parametrize("board", BOARDS)
def test_your_answer_to_a_question_with_any_other_change_is_left_out_and_the_panel_says_so(saved, shown, board):
    form = Form((Field("question_7", saved, "text", True, "company"),))
    lines = given_by(match.MINE, form, {"question_7": "Fake"})
    passed, changes = compared(lines, [box("question_7", shown, required=True)], board)
    assert passed == [] and changes == [{"question": saved, "what": "question changed: answer it yourself"}]
    assert compare.not_sent(lines, changes) == changes


@pytest.mark.parametrize(("shown", "passes"), [("x" * 1_000, True), ("x" * 999 + "y", False), ("x" * 5_000, True)])
def test_a_label_is_compared_up_to_the_field_s_limit(shown, passes):
    """A Field keeps 1,000 characters of a label, saved and drawn alike."""
    form = Form((Field("question_7", "x" * 1_000, "text", True, "company"),))
    passed, _ = compared(given_by(match.MINE, form, {"question_7": "Fake"}), [box("question_7", shown)])
    assert (keys(passed) == ["question_7"]) is passes


@pytest.mark.parametrize("source", ["", match.REMEMBERED, match.MINE])
@pytest.mark.parametrize(
    ("shown", "ticked"),
    [("I agree to the privacy policy", True), ("I agree to the privacy policy*", True),
     ("I agree to the sale of my data", False), ("I agree to the privacy policy.", False), ("", False)],
)  # fmt: skip
def test_a_consent_is_ticked_only_under_the_same_words(source, shown, ticked):
    form = Form((Field("consent[a]", "I agree to the privacy policy", "consent", True, "privacy"),))
    lines = given_by(source, form, {"consent[a]": match.TICKED})
    passed, changes = compared(lines, [box("consent[a]", shown, "consent")])
    assert compare.pack(passed, {})[0] == ([{"key": "consent[a]", "kind": "consent", "value": "yes"}] if ticked else [])
    assert changes == ([] if ticked else [{"question": "I agree to the privacy policy", "what": compare.REWORDED}])


AGREE = "I agree to the privacy policy"


@pytest.mark.parametrize(("shown", "chosen"), [(AGREE, True), ("I agree to sell my data", False)])
def test_a_remembered_consent_given_by_a_choice_is_chosen_only_under_the_same_words(shown, chosen):
    lines = given_by(match.REMEMBERED, Form((yes_no("question_9", AGREE),)), {"question_9": ("Yes",)})
    passed, changes = compared(lines, [box("question_9", shown, "single", True, choices=offered("Yes", "No"))])
    assert compare.pack(passed, {})[0] == ([{"key": "question_9", "kind": "single", "value": "Yes"}] if chosen else [])
    assert changes == ([] if chosen else [{"question": AGREE, "what": compare.REWORDED}])


def test_your_file_still_passes_on_its_key_and_kind_alone():
    form = Form((Field("resume", "Resume/CV", "file", True, "standard"),))
    passed, changes = compared(given_by(match.MINE, form, {"resume": RESUME_PDF}), [box("resume", "Upload", "file")])
    assert keys(passed) == ["resume"] and said(changes) == {"Resume/CV": FILE_UNCHECKED}


@pytest.mark.parametrize("board", BOARDS)
def test_a_questionnaire_fact_still_passes_on_its_key_alone(board):
    form = Form((Field("phone", "Phone", "text", True, "standard"),))
    lines = given_by("Questionnaire: Contact", form, {"phone": "Fake"})
    passed, changes = compared(lines, [box("phone", "Your mobile number")], board)
    assert keys(passed) == ["phone"] and changes == []


@pytest.mark.parametrize(
    ("saved", "shown"), [(WORK, WORK.rstrip("?")), ("Own a caf\u00e9?", "Own a cafe\u0301?"), (WORK, SPONSOR)]
)
def test_your_answer_on_a_lever_place_key_needs_both_checks_of_the_words_and_is_said_once(saved, shown):
    """A "?" passes the place's check and fails yours, an accent spelled another way the other way round, and another
    question fails both."""
    key = "cards[c-1][field0]"
    drawn = box(key, shown, "single", True, choices=offered("Yes", "No"))
    passed, changes = compared(given_by(match.MINE, Form((yes_no(key, saved),)), {key: ("Yes",)}), [drawn])
    assert passed == [] and changes == [{"question": saved, "what": compare.REWORDED}]


def test_a_reworded_question_only_takes_its_own_answer_out_of_the_pack():
    lines = given_by(match.MINE, FOUR, FOUR_VALUES)
    same, _ = compared(lines, list(FOUR_DRAWN.values()))
    passed, changes = compared(lines, list((FOUR_DRAWN | {"why": box("why", "Why not Acme?", "long_text")}).values()))
    assert compare.pack(passed, {}) == ([item for item in compare.pack(same, {})[0] if item["key"] != "why"], [])
    assert changes == [{"question": "Why Acme?", "what": compare.REWORDED}]


def test_choices_are_counted_so_one_gone_is_a_change():
    form = Form((Field("level", "Level", "single", True, "company", choices=(Choice("A", "1"), Choice("a", "2"))),))
    drawn_once = [box("level", "Level", "single", True, choices=offered("A"))]
    passed, changes = compared(lines_of(form, {"level": ("1",)}), drawn_once)
    assert passed == [] and said(changes) == {"Level": CHOICES}


def test_a_choice_that_can_t_be_told_apart_passes_and_stays_out_of_the_pack():
    form = Form((Field("level", "Level", "single", True, "company", choices=(Choice("A", "1"), Choice("a", "2"))),))
    drawn_twice = [box("level", "Level", "single", True, choices=offered("A", "a"))]
    passed, changes = compared(lines_of(form, {"level": ("1",)}), drawn_twice)
    assert keys(passed) == ["level"] and said(changes) == {"Level": compare.ALIKE}
    assert compare.pack(passed, {})[0] == []


@pytest.mark.parametrize("status", ["decide", "left", "empty"])
def test_alike_choices_are_only_said_for_a_line_that_would_be_filled(status):
    form = Form((Field("level", "Level", "single", True, "company", choices=(Choice("A", "1"), Choice("a", "2"))),))
    line = replace(lines_of(form, {"level": ("1",)})[0], status=status)
    assert compared((line,), [box("level", "Level", "single", True, choices=offered("A", "a"))])[1] == []


def test_no_drawn_choices_passes_on_lever_and_ashby_too_and_says_so():
    """A custom drop-down's list shows only once it is opened, on every board: the plugin matches the choice itself."""
    boxes = FOUR_DRAWN | {"sponsor": box("sponsor", "Need sponsorship?", "single", True)}
    for board in (lever.DRAWN, ashby.DRAWN):
        passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()), board)
        assert "sponsor" in keys(passed) and said(changes) == {"Need sponsorship?": CHOICES_UNCHECKED}


def test_no_drawn_choices_passes_on_greenhouse_and_says_so():
    boxes = FOUR_DRAWN | {
        "sponsor": box("sponsor", "Need sponsorship?", "single", True),
        "teams": box("teams", "Which teams?", "multi"),
    }
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()), greenhouse.DRAWN)
    assert keys(passed) == list(FOUR_DRAWN)
    assert said(changes) == {"Need sponsorship?": CHOICES_UNCHECKED, "Which teams?": CHOICES_UNCHECKED}
    values = {item["key"]: item["value"] for item in compare.pack(passed, {})[0]}
    assert (values["sponsor"], values["teams"]) == ("No", ["Search"])  # the saved label, as nothing else is drawn


def test_other_drawn_choices_are_still_a_change_on_greenhouse():
    boxes = FOUR_DRAWN | {"sponsor": FOUR_DRAWN["sponsor"] | {"choices": offered("Maybe")}}
    passed, changes = compared(lines_of(FOUR, FOUR_VALUES), list(boxes.values()), greenhouse.DRAWN)
    assert "sponsor" not in keys(passed) and said(changes) == {"Need sponsorship?": CHOICES}


@pytest.mark.parametrize(
    ("drawn_as", "what"),
    [
        (box("race", "Race", "single", choices=offered("Decline")), None),
        (box("race", "Your race", "single", choices=offered("Decline")), None),
        (box("race", "Race", "multi", choices=offered("Decline")), KIND),
    ],
)
def test_a_saved_key_that_may_not_be_drawn_is_compared_when_it_is(drawn_as, what):
    form = Form((Field("race", "Race", "single", False, "eeo", choices=(Choice("Decline", "9"),)),))
    passed, changes = compared(lines_of(form, {"race": ("9",)}), [drawn_as], greenhouse.DRAWN)
    assert keys(passed) == ([] if what else ["race"])
    assert said(changes) == ({"Race": what} if what else {})


def test_a_key_beginning_like_an_undrawn_one_is_said_unchecked():
    form = Form((FOUR.fields[0], Field("demographic_12", "Age", "single", False, "demographic")))
    _, changes = compared(lines_of(form, {"name": "Fake"}), [FOUR_DRAWN["name"]], greenhouse.DRAWN)
    assert said(changes) == {"Age": UNCHECKED}


# The pack


@pytest.mark.parametrize("status", ["suggested", "decide", "left", "empty", "write", "hidden"])
def test_only_lines_to_fill_go_out(status):
    field = FOUR.fields[0]
    passed, changes = compared((match.Line(field, status, "Fake draft"),), [FOUR_DRAWN["name"]])
    assert keys(passed) == ["name"] and changes == []  # it still counts as a match
    assert compare.pack(passed, {})[0] == []


def test_a_value_in_the_body_never_reaches_the_pack():
    boxes = [FOUR_DRAWN["name"] | {"value": "from the page"}, FOUR_DRAWN["why"] | {"answer": "from the page"}]
    passed, _ = compared(lines_of(FOUR, FOUR_VALUES), boxes)
    assert "from the page" not in json.dumps(compare.pack(passed, {})[0])


def test_a_pack_never_holds_a_path():
    form = Form((
        Field("resume", "Resume/CV", "file", True, "standard"),
        Field("cover_letter", "Cover Letter", "file", False, "standard"),
    ))  # fmt: skip
    letter = "/fake/folder/letter-v1.pdf"
    lines = lines_of(form, {"resume": RESUME_PDF, "cover_letter": letter})
    passed, _ = compared(lines, [box("resume", "Attach", "file"), box("cover_letter", "Attach", "file")])
    both = DOCUMENTS | {"cover_letter": ("Cover letter v1", Path(letter))}
    found = compare.pack(passed, both)[0]
    assert [item["value"] for item in found] == [{"slot": "resume"}, {"slot": "cover_letter"}]
    assert "/fake" not in json.dumps(found)


def test_a_file_that_is_no_document_stays_out():
    form = Form((Field("resume", "Resume/CV", "file", True, "standard"),))
    passed, _ = compared(lines_of(form, {"resume": "/fake/folder/other.pdf"}), [box("resume", "Attach", "file")])
    assert compare.pack(passed, DOCUMENTS)[0] == []


def test_a_consent_is_a_tick_and_nothing_else_is():
    form = Form((Field("consent[a]", "I agree", "consent", False, "privacy"),))
    drawn_box = [box("consent[a]", "I agree", "consent")]
    passed, _ = compared(lines_of(form, {"consent[a]": match.TICKED}), drawn_box)
    assert compare.pack(passed, {})[0] == [{"key": "consent[a]", "kind": "consent", "value": "yes"}]
    passed, _ = compared(lines_of(form, {"consent[a]": "no thanks"}), drawn_box)
    assert compare.pack(passed, {})[0] == []


# A hostile page


@pytest.mark.parametrize(
    "item",
    [
        None, 1, "email", [GOOD_BOX],
        {"label": "Email", "kind": "text", "required": True},
        {"key": "email", "kind": "text", "required": True},
        {"key": "email", "label": "Email", "required": True},
        {"key": "email", "label": "Email", "kind": "text"},
        GOOD_BOX | {"key": ""}, GOOD_BOX | {"key": 1}, GOOD_BOX | {"key": None}, GOOD_BOX | {"key": ["email"]},
        GOOD_BOX | {"key": "x" * 1001},
        GOOD_BOX | {"label": 1}, GOOD_BOX | {"label": None}, GOOD_BOX | {"label": ["Email"]},
        GOOD_BOX | {"kind": "dropdown"}, GOOD_BOX | {"kind": 1}, GOOD_BOX | {"kind": None},
        GOOD_BOX | {"kind": ["text"]}, GOOD_BOX | {"kind": {"a": 1}},
        GOOD_BOX | {"required": 1}, GOOD_BOX | {"required": "true"}, GOOD_BOX | {"required": None},
        GOOD_BOX | {"choices": None}, GOOD_BOX | {"choices": "Yes"}, GOOD_BOX | {"choices": {"label": "Yes"}},
        GOOD_BOX | {"choices": ["Yes"]}, GOOD_BOX | {"choices": [None]}, GOOD_BOX | {"choices": [{"label": "Yes"}]},
        GOOD_BOX | {"choices": [{"value": "1"}]}, GOOD_BOX | {"choices": [{"label": 1, "value": "1"}]},
        GOOD_BOX | {"choices": [{"label": "Yes", "value": 1}]},
        GOOD_BOX | {"accept": None}, GOOD_BOX | {"accept": ".pdf"}, GOOD_BOX | {"accept": [1]},
    ],
)  # fmt: skip
def test_anything_wrong_in_a_drawn_field_refuses_the_whole_list(item):
    with pytest.raises(ValueError):  # noqa: PT011 (the only thing the route needs to know)
        compare.fields_from([GOOD_BOX, item])


def test_every_kind_of_box_is_known():
    kinds = ("text", "long_text", "single", "multi", "file", "location", "consent", "unknown")
    found = compare.fields_from([box(kind, "Label", kind) for kind in kinds])
    assert [field.kind for field in found] == list(kinds)


def test_a_key_of_1000_characters_is_read_and_help_is_not():
    (found,) = compare.fields_from([GOOD_BOX | {"key": "x" * 1000, "help": 1}])
    assert found.key == "x" * 1000 and found.help == ""


def test_choices_and_file_types_may_be_left_out_or_given():
    (found,) = compare.fields_from([GOOD_BOX | {"choices": offered("Yes"), "accept": [".pdf"]}])
    assert found.choices == (Choice("Yes", "site-0"),) and found.accept == (".pdf",)


def test_hidden_boxes_are_dropped_and_a_repeated_key_keeps_the_first():
    found = compare.fields_from([GOOD_BOX, GOOD_BOX | {"label": "Second"}, box("token", "Token", "hidden")])
    assert [(field.key, field.label) for field in found] == [("email", "Email")]


def test_a_long_label_is_cut_in_what_is_said():
    _, changes = compared(lines_of(Form(()), {}), [box("extra", "x" * 2000)])
    assert changes == [{"question": form_shows("x" * 100 + "…"), "what": NEW}]


def test_invisible_characters_are_taken_out_of_a_drawn_label():
    (found,) = compare.fields_from([box("extra", "Fake\x00 \x07label\n")])
    assert found.label == "Fake label"


@pytest.mark.parametrize(("extra", "more"), [(100, None), (101, 1), (150, 50)])
def test_at_most_100_changes_and_then_how_many_more(extra, more):
    _, changes = compared(lines_of(Form(()), {}), [box(f"key_{number}", f"Label {number}") for number in range(extra)])
    assert len(changes) == extra  # cut only when saved, so a report can add to them and the count stays true
    changes = compare.at_most(changes)
    assert len(changes) == (100 if more is None else 101)
    assert changes[99] == {"question": form_shows("Label 99"), "what": NEW}
    if more:
        assert changes[100] == {"question": f"{more:,} more", "what": "not shown here"}


# Kinds drawn another way, choices spelled another way, and answers that don't go


def test_a_multi_select_drawn_as_a_drop_down_passes_and_a_radio_group_does_not():
    form = Form((Field("team", "Team", "multi", False, "company", choices=(Choice("Search", "1"),)),))
    lines = lines_of(form, {"team": ("1",)})
    assert keys(compared(lines, [box("team", "Team", "single")], greenhouse.DRAWN)[0]) == ["team"]
    passed, changes = compared(lines, [box("team", "Team", "single", choices=offered("Search"))])
    assert passed == [] and said(changes) == {"Team": KIND}


@pytest.mark.parametrize(("choices", "passes"), [([], True), (offered("I agree"), True), (offered("a", "b"), False)])
def test_a_consent_drawn_as_a_lone_tick_box_passes(choices, passes):
    form = Form((Field("consent[a]", "I agree", "consent", False, "privacy"),))
    lines = lines_of(form, {"consent[a]": match.TICKED})
    passed, changes = compared(lines, [box("consent[a]", "I agree", "multi", choices=choices)])
    assert (keys(passed) == ["consent[a]"]) is passes
    assert (compare.pack(passed, {})[0] == [{"key": "consent[a]", "kind": "consent", "value": "yes"}]) is passes
    assert said(changes) == ({} if passes else {"I agree": KIND})


def sized(saved, drawn):
    form = Form((Field("size", "Size", "single", True, "company", choices=(Choice(saved, "1"),)),))
    passed, changes = compared(
        lines_of(form, {"size": ("1",)}), [box("size", "Size", "single", True, choices=offered(drawn))]
    )
    return passed, changes


@pytest.mark.parametrize(
    ("saved", "drawn"),
    [
        ("Prefer not to say", "Prefer not to say."),
        ("No, thanks", "No thanks"),
        ("1-3 years", "1 - 3 years"),
        (" Yes ", "Yes"),
    ],
)
def test_plain_punctuation_case_and_edge_spaces_in_a_choice_don_t_count(saved, drawn):
    passed, changes = sized(saved, drawn)
    assert changes == [] and compare.pack(passed, {})[0] == [{"key": "size", "kind": "single", "value": drawn}]


@pytest.mark.parametrize(
    ("saved", "drawn"), [("1-3 years", "13 years"), ("< 18", "> 18"), ("< 18", "18"), ("18+", "18")]
)
def test_a_symbol_or_digit_that_changes_the_meaning_still_counts(saved, drawn):
    passed, changes = sized(saved, drawn)
    assert passed == [] and said(changes) == {"Size": CHOICES}


def test_two_choices_alike_after_loosening_are_not_sent():
    saved = (Choice("Yes.", "1"), Choice("Yes!", "2"))
    form = Form((Field("size", "Size", "single", True, "company", choices=saved),))
    lines = lines_of(form, {"size": ("1",)})
    passed, changes = compared(lines, [box("size", "Size", "single", True, choices=offered("Yes,", "Yes;"))])
    assert said(changes) == {"Size": compare.ALIKE} and compare.pack(passed, {})[0] == []
    passed, changes = compared(lines, [box("size", "Size", "single", True, choices=offered("yes.", "YES!"))])
    assert compare.pack(passed, {})[0] == [{"key": "size", "kind": "single", "value": "yes."}]


def test_an_exact_match_beats_a_looser_twin():
    form = Form((Field("size", "Size", "single", True, "company", choices=(Choice("Yes", "1"), Choice("Yes.", "2"))),))
    found = form.fields[0]
    assert [choice.value for choice in match.named(found, "yes", own=False)] == ["1"]
    assert [choice.value for choice in match.named(found, " Yes ")] == ["1"]
    assert [choice.value for choice in match.named(found, "yes!", own=False)] == ["1", "2"]


def test_a_file_that_is_no_longer_on_file_and_a_consent_that_is_not_a_tick_are_said():
    form = Form((Field("resume", "Resume/CV", "file", True, "standard"), Field("c", "I agree", "consent", False, "x")))
    lines = lines_of(form, {"resume": "/fake/folder/other.pdf", "c": "no thanks"})
    passed, _ = compared(lines, [box("resume", "Attach", "file"), box("c", "I agree", "consent")])
    sent, unsent = compare.pack(passed, DOCUMENTS)
    assert sent == [] and said(unsent) == {
        "Resume/CV": "the PDF on file changed since you said yes",
        "I agree": "your answer isn't a tick, so nothing was set",
    }


def test_not_sent_lists_only_answers_of_yours_that_did_not_go():
    changes = [
        {"question": "Level", "what": CHOICES},
        {"question": "Resume/CV", "what": FILE_UNCHECKED},
        {"question": "Team", "what": CHOICES_UNCHECKED},
        {"question": "Skipped one", "what": GONE},
        {"question": form_shows("Anything else?"), "what": NEW},
    ]
    lines = tuple(
        match.Line(Field(name, name, "text", False, "x"), status, "v")
        for name, status in [("Level", "fill"), ("Resume/CV", "fill"), ("Team", "fill"), ("Skipped one", "decide")]
    )
    assert compare.not_sent(lines, changes) == [{"question": "Level", "what": CHOICES}]


def test_a_document_that_does_not_exist_yet_is_said_in_the_pack_and_the_panel():
    form = Form(
        (Field("resume", "Resume/CV", "file", True, "standard"), Field("cover_letter", "Cover", "file", False, "x"))
    )
    lines = tuple(
        match.Line(found, status, note=match.NO_PDF[found.key])
        for found, status in zip(form.fields, ("decide", "empty"), strict=True)
    )
    passed, changes = compared(lines, [box("resume", "Attach", "file"), box("cover_letter", "Attach", "file")])
    sent, unsent = compare.pack(passed, {})
    assert sent == [] and said(unsent) == {"Resume/CV": match.NO_PDF["resume"], "Cover": match.NO_PDF["cover_letter"]}
