"""The privacy filter, with a made-up person: hiding, putting back, the last check, and refusing without a name."""

import re
import unicodedata
from itertools import product
from pathlib import Path

import pytest
from test_tiles import RESUME_CLS

from app.documents import privacy
from app.documents.privacy import PrivacyError, PrivacyStop
from app.documents.tiles import Tile, read_tiles
from app.resume import GROUP

CONTACT = {
    "full_name": "Alex Example", "preferred_name": "Lex", "email": "alex@example.com", "phone": "+1 (555) 010-0199",
    "street": "12 Fake Hill Rd", "github": "https://github.com/alex-example", "linkedin": "",
}  # fmt: skip
PLACEHOLDERS = re.compile(r"\[my name [0-9]+\] and \[my name [0-9]+\] built it")
PAPER = Tile("pub-0001", "publication", "Publications", {"name": "A. Example and S. Sample. Fake Paper. 2025.",
    "link": "https://example.org/paper"})  # fmt: skip


ABOUT = (
    "Alex Example (alex@EXAMPLE.com, 555.010.0199, 5550100199) lives at 12 fake hill rd; see "
    "github.com/alex-example/ and https://www.example.org/paper. Authors: A. Example, Example, Alex; Lex wrote it."
)


def shield(old_names=False):
    return privacy.shield(CONTACT, [RESUME_CLS], [*read_tiles(RESUME_CLS).tiles, PAPER], old_names)


def test_contact_details_become_placeholders():
    assert shield().outgoing(ABOUT) == (  # [my name 3] is "Example, Alex", 4 "A. Example", 9 the preferred name alone
        "[my name] ([my email], [my phone], [my phone]) lives at [my street address]; see [github link] and "
        "[website link]. Authors: [my name 4], [my name 3]; [my name 9] wrote it."
    )


def test_a_draft_from_before_its_details_were_kept_is_put_back_in_the_old_names():
    old = shield(old_names=True)
    assert old.outgoing(ABOUT) == (  # exactly as before 8E: one series of numbers for every link
        "[ME] ([EMAIL], [PHONE], [PHONE]) lives at [ADDRESS]; see [LINK] and [LINK-2]. "
        "Authors: [ME-4], [ME-3]; [ME-9] wrote it."
    )
    assert old.restore("[LINK-2] by [ME]; [github link]") == "https://example.org/paper by Alex Example; [github link]"


def test_each_link_is_named_by_the_site_in_its_own_address():
    contact = {"full_name": "Alex Example", "linkedin": "https://www.linkedin.com/in/alex-example",
               "github": "https://github.com/alex-example", "portfolio": "https://alex-example.github.io",
               "scholar": "https://scholar.google.co.uk/citations?user=FAKE",
               "other_link": "https://notgithub.com/alex"}  # fmt: skip
    look_alike = Tile("pub-0003", "publication", "Publications",
                      {"name": "Fake. 2025.", "link": "https://github.com.evil.example/alex"})  # fmt: skip
    shown_as_github = r"\href{https://example.net/alex}{github.com/alex-example}"  # the text shown never names it
    filter_ = privacy.shield(contact, [shown_as_github], [look_alike])
    named = {value: placeholder for _, value, placeholder in filter_.values if value.startswith("https://")}
    assert named == {
        "https://www.linkedin.com/in/alex-example": "[linkedin link]",
        "https://github.com/alex-example": "[github link]",
        "https://alex-example.github.io": "[github link 2]",  # each site's links numbered on their own
        "https://scholar.google.co.uk/citations?user=FAKE": "[google scholar link]",
        "https://notgithub.com/alex": "[website link]",
        "https://github.com.evil.example/alex": "[website link 2]",
        "https://example.net/alex": "[website link 3]",
    }  # fmt: skip


def test_a_placeholder_in_other_capitals_is_put_back_but_other_link_never_is():
    restored = shield().restore("[My Name] at [GITHUB LINK]; [other link] and [Other Link] stay")
    assert restored == "Alex Example at https://github.com/alex-example; [other link] and [Other Link] stay"
    assert shield().details("[My Name] and [other link]") == {"[My Name]": "Alex Example"}
    assert privacy.PLACEHOLDER.search("[other link] or [me] or [Link-2]") is None  # the old names only as they were


def test_every_placeholder_name_is_recognised_plain_and_numbered():
    assert {*privacy.SITES, privacy.WEBSITE} <= set(privacy.NAMES)  # a new site is a new name
    for name in privacy.NAMES:
        assert all(privacy.PLACEHOLDER.fullmatch(found) for found in (f"[{name}]", f"[{name} 2]", f"[{name.upper()}]"))
    for name in privacy.OLD_NAMES.values():
        assert privacy.PLACEHOLDER.fullmatch(f"[{name}]") and privacy.PLACEHOLDER.fullmatch(f"[{name}-2]")


def test_each_detail_always_gets_the_same_placeholder():
    first, again = shield(), shield()
    text = "Alex Example, alex@example.com, (555) 010-0199, https://github.com/alex-example"
    assert first.outgoing(text) == again.outgoing(text) == "[my name], [my email], [my phone], [github link]"


def test_a_draft_keeps_what_each_of_its_placeholders_stood_for():
    assert shield().details("Mail [my email], see [website link 9]; [my email] again") == {
        "[my email]": "alex@example.com"
    }
    assert privacy.restore("[EMAIL] or [ME]", {"[EMAIL]": "old@example.com"}) == "old@example.com or [ME]"


def test_putting_back_restores_the_exact_text():
    text = "A. Example and Lex built it; mail alex@example.com or call +1 (555) 010-0199; https://example.org/paper"
    filter_ = shield()
    hidden = filter_.outgoing(text)
    assert "Example" not in hidden and filter_.restore(hidden) == text
    assert filter_.restore("[website link 9] and [my name]") == "[website link 9] and Alex Example"  # unknown: stays


def test_the_resume_header_details_are_hidden_too():
    filter_ = privacy.shield({"full_name": "Alex Example"}, [RESUME_CLS], [])
    assert filter_.outgoing("alex@example.com, (555) 010-0199, https://example.com/alex") == (
        "[my email], [my phone], [website link]"
    )


def test_the_headers_of_every_source_are_hidden():
    uploaded = RESUME_CLS.replace("alex@example.com", "lex.work@example.org").replace("(555) 010-0199", "480 555 0123")
    filter_ = privacy.shield({"full_name": "Alex Example"}, [RESUME_CLS, uploaded], [])
    assert filter_.outgoing("alex@example.com or lex.work@example.org, 480-555-0123") == (
        "[my email] or [my email 2], [my phone 2]"
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Alex Li", "Li, A., Doe, B. (2023) and A. J. Li and B. Doe; A.J. Li; Li, A. J.; Alex J. Li built it"),
        ("Jose Example", "José Example and JOSÉ EXAMPLE"),
        ("José Example", "Jose Example and J. Exámple"),
        ("François Dvořák", "Francois Dvorak and Dvorak, F."),
        ("Søren Kierkegaard-Test", "Soren Kierkegaard-Test"),
    ],
)
def test_short_surnames_middle_initials_and_accents_are_hidden(name, text):
    hidden = privacy.shield({"full_name": name}, [], []).outgoing(text)
    assert not {"Li", "Jose", "José", "JOSÉ", "Exámple", "Dvorak", "Soren"} & set(hidden.replace(",", " ").split())


def test_the_name_at_the_top_of_each_source_is_hidden_too():
    jake = r"\begin{document}\begin{center}\textbf{\Huge \scshape Sam Sample-Person}\end{center}\section{Work}"
    filter_ = privacy.shield({"full_name": "Alexander Example"}, [RESUME_CLS, jake], [])
    assert PLACEHOLDERS.fullmatch(filter_.outgoing("Alex Example and S. Sample-Person built it"))


@pytest.mark.parametrize(
    "header", [r"\name{Alex}{Example}", r"\firstname{Alex}\familyname{Example}", r"\name{Alex} {Example}"]
)
def test_a_name_given_in_two_parts_at_the_top_of_a_source_is_hidden_too(header):
    filter_ = privacy.shield({"full_name": "Alexander Smith"}, [header + r"\begin{document}"], [])
    hidden = filter_.outgoing("Alex Example built it")
    assert "Alex" not in hidden and "Example" not in hidden and hidden.endswith("built it")


@pytest.mark.parametrize(
    "header", [r"\name{Sam Sample}{Engineer}", r"\name{Sam Sample}{\textbf{Engineer}}", r"\name{Sam Sample}{}"]
)
def test_a_first_group_that_is_a_full_name_ignores_the_group_after_it(header):
    assert privacy._header_name(header) == "Sam Sample"


@pytest.mark.parametrize(
    "header", [r"\name{Alex}{\textbf{2025}}", r"\name{Alex}{}", r"\firstname{Alex}", r"\name{Alex}"]
)
def test_an_unusable_second_group_gives_no_name_and_raises_nothing(header):
    assert privacy._header_name(header) == ""


OLD_HEADER = re.compile(rf"\\(?:name|author)\s*({GROUP})|\\(?:Huge|huge|LARGE|Large)(?![A-Za-z@])([^\n}}]*)")


def old_header_name(latex):
    """The reading of the name at the top of a source as it was before the two-part names were added."""
    for match in OLD_HEADER.finditer(privacy.header_latex(latex)):
        words = privacy.plain_text(match[1] or match[2]).split()
        if 2 <= len(words) <= 5 and all(privacy.NAME_WORD.fullmatch(word) for word in words):
            return " ".join(words)
    return ""


def plain_header_names(latex):
    """The reading of the names at the top of a source as it was before accent codes were read: plain words only."""
    names = [old_header_name(latex)]
    for match in privacy.TWO_PART.finditer(privacy.header_latex(latex)):
        first, last = match[1] or match[3], match[2] or match[4]
        if privacy.PLAIN_GROUP.fullmatch(first) and privacy.PLAIN_GROUP.fullmatch(last):
            words = f"{first[1:-1]} {last[1:-1]}".split()
            if 2 <= len(words) <= 5 and all(privacy.NAME_WORD.fullmatch(word) for word in words):
                names.append(" ".join(words))
    return names


FIRSTS = (r"\name{Alex}", r"\name{Alex Example}", r"\author{Alex}", r"\author{Alex Example}", r"\firstname{Alex}",
          r"\name{Jos\'e}", r"\firstname{Jos{\'e}}", "\\name{Jose\u0301}", r"\name{Zo\"{e} Ana}")  # fmt: skip
SECONDS = ("", "{Example}", r"\familyname{Example}", r"{\LARGE Sam Sample}", "{}", r"{\textbf{Example}}",
           r"{Garc\'ia}", r"\lastname{Garc\'{i}a}", "{Garci\u0301a}", r"{Gar\c{c}\~na}", r"{M\"uller\\}",
           r"{\textbf{Garc\'ia}}")  # fmt: skip
BODIES = ("", r"{\Huge Sam Sample}", r"\begin{document}{\Large Sam Sample}",
          r"\firstname{Zo\"e}\lastname{M\"uller} \name{Sam}{Sample}")  # fmt: skip
SEPARATORS = ("", " ", "\n")
PROBE = "Sam Sample Alex Example built it; Sam wrote; Alex wrote; Example too; José García, Jose Garcia; Zoë Müller"


def test_the_header_reading_only_ever_hides_more_than_the_old_one_did(monkeypatch):
    contact = {"full_name": "Zed Questionnaire"}
    probe_words, added = set(PROBE.split()), 0
    for first, second, body, gap in product(FIRSTS, SECONDS, BODIES, SEPARATORS):
        shape = f"{first}{gap}{second}\n{body}"
        plain, names = plain_header_names(shape), privacy._header_names(shape)
        assert privacy._header_name(shape) == old_header_name(shape)  # the old reading is untouched
        assert names[: len(plain)] == plain, shape  # every name read before, in its place (the old reading first)
        added += len(names) > len(plain)
        now = privacy.shield(contact, [shape], []).outgoing(PROBE).split()
        for before_names in (lambda source: [old_header_name(source)], plain_header_names):
            with monkeypatch.context() as old:
                old.setattr(privacy, "_header_names", before_names)
                before = privacy.shield(contact, [shape], []).outgoing(PROBE).split()
            assert {word for word in now if word in probe_words} <= {word for word in before if word in probe_words}
    assert added == 522  # shapes in which a name written with accent codes or marks is read too


def test_an_author_with_a_first_name_only_followed_by_a_big_name_still_hides_that_big_name():
    shape = "\\author{Alex}\n{\\Huge Sam Sample}"
    hidden = privacy.shield({"full_name": "Zed Questionnaire"}, [shape], []).outgoing("Sam Sample built it; Sam wrote")
    assert "Sam" not in hidden and "Sample" not in hidden


@pytest.mark.parametrize(
    "header",
    [r"\author{Alex}{Example}", r"\name{Alex}{\textbf{2025}}", r"\firstname{Alex}", r"\name{Jos\'e}{\textbf{Garc\'ia}}",
     r"\name{Jos\'e}{Garc\'ia\\}", r"\name{\href{https://example.org}{Jos\'e}}{Garc\'ia}",
     r"\name{Jos\'e}{\small Garc\'ia}", r"\firstname{Jos\'e}\lastname{jose@example.com}"],
)  # fmt: skip
def test_no_two_part_name_is_added_for_an_author_a_command_or_a_lone_first_name(header):
    assert privacy._header_names(header) == [""]


@pytest.mark.parametrize(
    ("header", "name"),
    [
        (r"\name{Jos\'e}{Garc\'ia}", "Jose Garcia"),
        (r"\name{Jos\'{e}}{Garc\'{i}a}", "Jose Garcia"),
        (r"\name{Jos{\'e}} {Garc{\'i}a}", "Jose Garcia"),
        (r"\firstname{Zo\"e}\familyname{M\"{u}ller}", "Zoe Muller"),
        (r"\firstname{Fran\c{c}ois}\lastname{P\`ere-No\^el}", "Francois Pere-Noel"),
        (r"\name{\v{S}t\v epa\~n}{Gr\o{}nlund-\AA{}berg}", "Stepan Gronlund-Aberg"),
        (r"\name{\L ucja}{Wa\l\c{e}sa Stra\ss{}er}", "Lucja Walesa Strasser"),
        ("\\name{Jose\u0301}{Garci\u0301a}", "José García"),  # a letter and its mark: one Unicode spelling
        ("\\name{Jos\\'e}{Garci\u0301a}", "Jose García"),
    ],
)
def test_a_two_part_name_with_accent_codes_or_marks_is_read_as_letters(header, name):
    assert privacy._header_names(header + r"\begin{document}") == ["", name]


@pytest.mark.parametrize(
    "header",
    [r"\name{Jos\'e}{Garc\'ia}", r"\firstname{Jos{\'e}}\lastname{Garc\'{i}a}", "\\name{Jose\u0301}{Garci\u0301a}"],
)
def test_an_accented_two_part_name_is_hidden_in_every_spelling(header):
    filter_ = privacy.shield({"full_name": "Zed Questionnaire"}, [header + r"\begin{document}"], [])
    hidden = filter_.outgoing("José García, Jose Garcia, JOSÉ GARCÍA and García, J. built it")
    assert not re.search("(?i)jos|garc", hidden) and hidden.endswith("built it")


def test_a_two_part_name_written_composed_or_decomposed_is_one_name():
    composed, decomposed = "\\name{Jos\u00e9}{Garc\u00eda}\n", "\\name{Jose\u0301}{Garci\u0301a}\n"
    assert privacy._header_names(composed) == privacy._header_names(decomposed) == ["", "José García"]
    filter_ = privacy.shield({"full_name": "Zed Questionnaire"}, [composed, decomposed], [])
    assert [value for _, value, _ in filter_.values].count("José García") == 1


@pytest.mark.parametrize("form", ["NFC", "NFD"])  # an accent as one character, or as a letter and a mark
def test_a_spelling_found_in_the_sources_comes_back_exactly(form):
    authors = unicodedata.normalize(form, "A. J. Example and J. Exámple. Fake. 2025.")
    filter_ = privacy.shield(
        CONTACT, [RESUME_CLS], [Tile("pub-0002", "publication", "Publications", {"name": authors})]
    )
    hidden = filter_.outgoing(authors)
    assert "Ex" not in hidden and filter_.restore(hidden) == unicodedata.normalize("NFC", authors)


def test_an_accent_written_as_a_letter_and_a_mark_is_one_name():
    assert privacy.shield({"full_name": "José Example"}, [], []).outgoing("Jose\u0301 Example") == "[my name]"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Contact alexander.example@tum.de", "an email address"),
        ("write to example@lab.fake-uni.ac.jp", "an email address"),
        ("Contact alexander.example@uni.museum", "an email address"),  # an ending the web check doesn't know
        ("write to example@LAB.UNI.AC.JP", "an email address"),
        ("Alex Example, 480–555–0100", "a phone number"),
    ],
)
def test_text_leaves_only_hidden_and_checked(text, kind):
    with pytest.raises(PrivacyStop) as stop:  # the placeholder inside the address must not hide it from the last check
        shield().outgoing(text)
    assert str(stop.value) == kind


def test_outgoing_text_is_the_hidden_text():
    assert shield().outgoing("Alex Example built it with Lex.") == "[my name] built it with [my name 9]."


def test_text_not_yours_is_hidden_exactly_like_yours_but_keeps_its_own_addresses():
    filter_ = shield()
    for text in (ABOUT, "A. Example and Lex built it; https://example.org/paper", "Alex Example built it with Lex."):
        assert filter_.not_yours(text) == filter_.as_seen(text) == filter_.outgoing(text)  # the same hiding
    ad = "Ask Alex Example: apply at jobs.fake-corp.com, hr@fake-corp.com or 1-800-555-0100, 100 Main Street."
    assert filter_.not_yours(ad) == ad.replace("Alex Example", "[my name]")
    with pytest.raises(PrivacyStop):
        filter_.outgoing(ad)


def test_knows_says_whether_a_text_is_whole_one_of_your_details_today():
    filter_ = shield()
    assert all(map(filter_.knows, ("alex@EXAMPLE.com", "Alex Example", "https://github.com/alex-example", "Lex")))
    assert not any(map(filter_.knows, ("old@example.com", "Alex Example wrote", "")))


def test_no_unnamed_route_around_the_last_check():
    assert not hasattr(privacy.Shield, "hide")  # the unnamed route around the last check stays gone
    app = Path(privacy.__file__).parents[1]
    users = [path.relative_to(app).as_posix() for path in sorted(app.rglob("*.py"))
             if re.search(r"\b_hide\b", path.read_text(encoding="utf-8"))]  # fmt: skip
    assert users == ["documents/privacy.py"]


def test_no_name_in_the_questionnaire_means_no_filter():
    with pytest.raises(PrivacyError, match="Fill in your full name in the Questionnaire first"):
        privacy.shield({"email": "alex@example.com"}, [RESUME_CLS], [])


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Reach me at sam@sample.org for details.", "an email address"),
        ("Call 480-555-0123 any time.", "a phone number"),
        ("Call +44 20 7946 0958.", "a phone number"),
        ("Code at https://example.net/x", "a web address"),
        ("Demo on www.sample.dev", "a web address"),
        ("See fake-project.io/demo", "a web address"),
        ("Moved to 221 Baker Street last year.", "a street address"),
        ("Call 480–555–0123 any time.", "a phone number"),  # en dashes
        ("Call 480\u2011555\u20110123 any time.", "a phone number"),  # non-breaking hyphens
        ("Call 480\u2009555\u00a00123 any time.", "a phone number"),  # thin and non-breaking spaces
        ("Site: sam-sample.de", "a web address"),
        ("Blog at sam.tech and sam-sample.ca", "a web address"),
        ("See Example.com for more", "a web address"),
        ("See SAMPLE.ORG/sam", "a web address"),
        ("Contact x@lab.fake-uni.ac.jp", "an email address"),
        ("Profile at forums.fast.ai/u/sam_sample", "a web address"),  # a tech name inside a longer address
        ("See socket.io/sam-sample", "a web address"),
        ("Host sam.socket.io", "a web address"),
        ("Profile at fast.ai:443/u/sam", "a web address"),
        ("See fast.ai#sam", "a web address"),
        ("See fast.ai?ref=sam", "a web address"),
        ("Stack: asp.net/c#", "a web address"),
        ("Docs at socket.io/redis", "a web address"),
        ("Founded EXAMPLE.COM", "a web address"),  # an ending in capitals
        ("Site SAMPLE.DEV", "a web address"),
        ("See ALEX-SAMPLE.ORG", "a web address"),
        ("Mirror at FAKE.DE", "a web address"),
        ("Write to sam@fast.ai", "an email address"),  # a tech name never hides an e-mail address
    ],
)
def test_the_last_check_stops_contact_like_items_and_names_only_the_kind(text, kind):
    with pytest.raises(PrivacyStop) as stop:
        privacy.last_check(text)
    assert str(stop.value) == kind


@pytest.mark.parametrize(
    "text",
    [
        "Built it in 2020 – 2024 with 40% fewer steps and 10,000,000 samples.",
        "Used Node.js, PyTorch 2.5.1 and CUDA 12.4 on 8 GPUs, e.g. for [LINK-1] by [ME].",
        "Built it for [github link 2] by [my name] of [my street address] ([website link], [my phone]).",
        "Improved 3 metrics by 25 percent along the lane.",
        "Ran from 2019 - 2023 (4 years) on 2 sites.",  # a year range with plain dashes is not a phone
        "Built REST APIs in ASP.NET Core and VB.NET, with ADO.NET and ML.NET.",  # tech names, not web addresses
        "Real-time chat with Socket.IO and socket.io; took the fast.ai course.",
        "Wrote run.sh, main.rs and lib.cc scripts from 2020–2024.",
        "Socket.IO, socket.io, and fast.ai.",  # a tech name alone, before a comma or at a sentence's end
        "Used socket.io-client in a fast.ai-style course on asp.net-based sites.",  # a hyphen and a word: still alone
        "Have you tried fast.ai? I liked it: fast.ai: great.",  # sentence marks, with a space after them
        "Used Json.NET, Akka.NET and System.IO with Character.AI.",
        "Holds a B.COM, B.Com, B.TECH and M.TECH; uses Google.Cloud.",  # degrees, not addresses
    ],
)
def test_ordinary_resume_text_passes_the_last_check(text):
    privacy.last_check(text)
