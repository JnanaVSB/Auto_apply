"""The privacy gate every cloud AI call must pass: your own text leaves this computer only through Shield.outgoing,
text that is not yours (a job ad, a site's questions, a model's words) only through Shield.not_yours. Your contact
details become placeholders before anything is sent and are put back only on this computer, when the PDF is built. A
last check stops your text when it still holds anything that looks like an email, phone number, web address or street
address. Values are never logged."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import cache
from itertools import pairwise

from app.documents.tiles import HREF, Tile, header_latex
from app.resume import ACCENT, GROUP, LETTER, plain_text

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SEPARATORS = r" ().\-\u00a0\u2000-\u200a\u2010-\u2013\u202f\u205f\u3000"  # spaces, dots, brackets, hyphens, dashes
PHONE = re.compile(rf"(?<![\w.])\+?\(?\d[\d{SEPARATORS}]{{8,}}\d(?!\w|\.\d)")  # a phone number with 10 to 15 digits
# Endings of personal web addresses; file types such as .sh, .rs, .pl or .cc are left out on purpose
ENDINGS = (
    "com|org|net|io|ai|dev|edu|gov|co|me|app|info|xyz|us|uk|ca|de|in|eu|tech|fr|nl|jp|cn|au|ch|kr|nz|ie|sg|hk|tw|il|br"
    "|ac|site|online|page|blog|cloud|tv"
)
# Endings that count in capitals: NET, IO, AI and TECH end tech names and degrees (ML.NET, System.IO, B.TECH)
CAPS = "|".join(ending.upper() for ending in ENDINGS.split("|") if ending not in ("net", "io", "ai", "tech"))
# A web address: https:// or www. in any case, else a name.ending with the ending in lower case or followed by "/", so
# tech names such as ASP.NET or Socket.IO are not addresses, or 2+ characters before an ending in CAPS (not B.COM)
WEB = re.compile(rf"(?i:https?://|www\.)|\b[\w-]+\.(?:(?:{ENDINGS})\b|(?i:{ENDINGS})/)|\b[\w-]{{2,}}\.(?:{CAPS})\b")
TECH_NAMES = {"asp.net", "vb.net", "ado.net", "socket.io", "fast.ai"}  # also websites, but never yours: allowed alone
# A tech name standing alone, not part of a longer address (forums.fast.ai/u/sam, sam.socket.io, fast.ai:443/u/sam or
# fast.ai?ref=sam); socket.io-client and fast.ai-style are still alone
ALONE = re.compile(
    rf"(?<![\w./-])(?:{'|'.join(map(re.escape, sorted(TECH_NAMES)))})(?![\w/]|\.\w|-(?!\w)|[:#?]\S)", re.I
)
STREET_WORDS = "Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl|Parkway|Pkwy"
STREET = re.compile(rf"\b\d{{1,6}}\s+(?:[A-Z][\w.'-]*\s+){{1,4}}(?:{STREET_WORDS})\b")  # e.g. 12 Fake Hill Rd
OLD_NAMES = {"my name": "ME", "my email": "EMAIL", "my phone": "PHONE", "my street address": "ADDRESS", "link": "LINK"}
# A link is named by the site in its own address, never by the text shown for it; any other is a website link
SITES = {
    "linkedin link": re.compile(r"(?:[\w-]+\.)*linkedin\.com"),
    "github link": re.compile(r"(?:[\w-]+\.)*github\.(?:com|io)"),
    "google scholar link": re.compile(r"scholar\.google\.(?:com?\.)?[a-z]{2,3}"),
}
WEBSITE = "website link"
NAMES = [*(name for name in OLD_NAMES if name != "link"), *SITES, WEBSITE]  # every placeholder's name today
# Today's names in any capitals ([My Name] is [my name]), and the names before 8E ([ME], [LINK-2]) as drafts keep them
PLACEHOLDER = re.compile(
    rf"\[(?:(?:{'|'.join(OLD_NAMES.values())})(?:-[0-9]+)?|(?i:(?:{'|'.join(NAMES)})(?: [0-9]+)?))\]"
)
WORD = re.compile(rf"(?:{PLACEHOLDER.pattern}|\S)+")  # no spaces, but a placeholder ([my name]) whole
LINKS = ("linkedin", "github", "portfolio", "scholar", "other_link")
NO_NAME = "Fill in your full name in the Questionnaire first: the privacy filter needs it to hide your name."
# The name at the top of a source: \name{..} or \author{..}, else its first big line, as in {\Huge Alex Example}
HEADER_NAME = re.compile(rf"\\(?:name|author)\s*({GROUP})|\\(?:Huge|huge|LARGE|Large)(?![A-Za-z@])([^\n}}]*)")
# moderncv and Awesome-CV give the name in two parts: one more name to hide, never in place of the one above
TWO_PART = re.compile(
    rf"\\name\s*({GROUP})\s*({GROUP})|\\firstname\s*({GROUP})\s*\\(?:familyname|lastname)\s*({GROUP})"
)
PLAIN_GROUP = re.compile(r"\{[^{}\\]*\}")  # a {..} argument of plain words: no command and no brace inside
NAME_WORD = re.compile(r"[^\W\d_]+(?:[.'’-][^\W\d_]*)*")  # letters, with dots, apostrophes or hyphens inside
LATIN = [chr(code) for code in range(0xC0, 0x250)]  # accented letters: Latin-1, Latin Extended-A and -B
STROKES = str.maketrans("øØłŁđĐıħĦ", "oOlLdDihH")  # letters Unicode doesn't split into a plain letter and a mark


class PrivacyError(Exception):
    """The filter can't be set up. Messages never include your details."""


class PrivacyStop(Exception):
    """Text that must not be sent; the message names only the kind of item found."""


@dataclass(frozen=True)
class Shield:
    """Your details, each with how it is found and its placeholder, in the order they are hidden."""

    values: tuple[tuple[re.Pattern, str, str], ...]  # (how it is found, the real text, its placeholder)

    def outgoing(self, text: str, other_link: str | None = None) -> str:
        """The way your own text leaves this computer: your details hidden, then the last check (else PrivacyStop).
        With `other_link`, a web address left in the text (none of yours) becomes that instead of stopping it."""
        hidden = self._hide(text)
        if other_link:
            hidden = WORD.sub(lambda word: other_link if _only_a_link(word[0]) else word[0], hidden)
        last_check(hidden)
        return hidden

    def not_yours(self, text: str) -> str:
        """The way text that is not yours leaves: a job ad, a site's questions, a model's words (a draft also repeats
        your entries, which the same message sends through outgoing). Your details are hidden exactly as in outgoing,
        but with no last check, since such text has web addresses, e-mails and phone numbers of its own. Never for
        your own words."""
        return self._hide(text)

    def as_seen(self, text: str) -> str:
        """Your own text as a model was shown it after outgoing (your details hidden), with no last check: kept to
        check a model's answer, and it may reappear inside a draft, which is sent through not_yours."""
        return self._hide(text)

    def knows(self, text: str) -> bool:
        """Whether `text`, whole, is one of your details today (it becomes a single placeholder)."""
        return bool(PLACEHOLDER.fullmatch(self._hide(text)))

    def _hide(self, text: str) -> str:
        text = unicodedata.normalize("NFC", text)  # one way of writing each accented letter
        for pattern, _, placeholder in self.values:
            text = pattern.sub(placeholder, text)
        return text

    def restore(self, text: str) -> str:
        return restore(text, self.details(text))

    def details(self, text: str) -> dict[str, str]:
        """The placeholders in `text` and the exact text each stands for: kept with a draft, so it is always put back
        as it was written, even after your details change and the placeholders are numbered differently."""
        real = {placeholder.lower(): value for _, value, placeholder in self.values}
        return {found: real[found.lower()] for found in PLACEHOLDER.findall(text) if found.lower() in real}


def restore(text: str, details: dict[str, str]) -> str:
    """Only on this computer: each placeholder back to its exact text, whatever its capitals (an unknown one is left as
    it is)."""
    known = {placeholder.lower(): value for placeholder, value in details.items()}
    return PLACEHOLDER.sub(lambda match: known.get(match[0].lower(), match[0]), text)


def shield(contact: dict, sources: list[str], tiles: list[Tile], old_names: bool = False) -> Shield:
    """The placeholders for your questionnaire's contact details, the headers of every source the Writer uses (your
    resume.tex and any uploaded files, as LaTeX; app/documents/writer_sources.py), and your tiles' links.
    `old_names`: the names before 8E, for a draft from before the details were kept with it."""
    name = " ".join(str(contact.get("full_name") or "").split())
    if not name:
        raise PrivacyError(NO_NAME)
    header = "\n".join(map(header_latex, sources))
    links = [contact.get(field) or "" for field in LINKS] + [tile.facts.get("link", "") for tile in tiles]
    links += [link for link in HREF.findall(header) if not link.startswith("mailto:")]
    emails = [contact.get("email") or "", *EMAIL.findall(header)]
    phones = [contact.get("phone") or "", *(match[0] for match in PHONE.finditer(header) if _is_phone(match[0]))]
    street = " ".join(str(contact.get("street") or "").split())
    names = _names(name, str(contact.get("preferred_name") or ""))
    names += [form for source in sources for other in _header_names(source) if other for form in _names(other, "")]
    # Each spelling of your name in your sources gets its own placeholder, so it comes back exactly as written
    tile_texts = ("\n".join([*map(str, tile.facts.values()), *tile.bullets]) for tile in tiles)
    texts = unicodedata.normalize("NFC", "\n".join([*map(plain_text, sources), *tile_texts]))
    names += [match[0] for form in names if form for match in _name_pattern(form).finditer(texts)]
    kinds = (  # emails and links before names, so a name inside an address never breaks the address up
        _numbered("my email", emails, lambda email: re.compile(re.escape(email), re.I), str.lower, old_names),
        _numbered("link", links, _link_pattern, _link_core, old_names),
        _numbered("my phone", phones, _phone_pattern, lambda phone: _digits(phone)[-10:], old_names),
        _numbered("my street address", [street], _name_pattern, str.lower, old_names),
        _numbered("my name", names, _name_pattern, lambda form: " ".join(form.split()), old_names),
    )
    # Longest first; at equal length the later one, so a spelling found in your sources goes before the general form
    return Shield(tuple(value for kind in kinds for value in sorted(kind[::-1], key=lambda value: -len(value[1]))))


def last_check(text: str) -> None:
    """Stop a call whose text (your part, never the public job ad) still holds a contact-like item."""
    text = PLACEHOLDER.sub("x", text)  # a placeholder inside an address (alexander.[ME-6]@uni.de) must not hide it
    if EMAIL.search(text):
        raise PrivacyStop("an email address")
    if any(_is_phone(match[0]) for match in PHONE.finditer(text)):
        raise PrivacyStop("a phone number")
    if WEB.search(ALONE.sub(" ", text)):
        raise PrivacyStop("a web address")
    if STREET.search(text):
        raise PrivacyStop("a street address")


def _only_a_link(word: str) -> bool:
    """A web address, as the last check reads it. Tech names such as ASP.NET aren't, and neither is a word holding an
    e-mail address, which the last check then stops."""
    seen = PLACEHOLDER.sub("x", word)
    return not EMAIL.search(seen) and bool(WEB.search(ALONE.sub(" ", seen)))


def _numbered(kind: str, found: list[str], pattern, same, old: bool) -> list[tuple[re.Pattern, str, str]]:
    """[my email], [my email 2], ... for each different value, in the order found, a link named by its site and each
    name numbered on its own ([EMAIL], [EMAIL-2] and [LINK-3] with the old names); empty values and repeats left out."""
    seen, values, counts = set(), [], Counter()
    for value in (text.strip() for text in found):
        if value and same(value) and same(value) not in seen:
            seen.add(same(value))
            name = OLD_NAMES[kind] if old else _site(value) if kind == "link" else kind
            counts[name] += 1
            number = f"{'-' if old else ' '}{counts[name]}" if counts[name] > 1 else ""
            values.append((pattern(value), value, f"[{name}{number}]"))
    return values


def _site(link: str) -> str:
    host = re.match(r"[^/:?#]*", _link_core(link))[0]
    return next((name for name, hosts in SITES.items() if hosts.fullmatch(host)), WEBSITE)


def _names(name: str, preferred: str) -> list[str]:
    """Your name as it is usually written: in full, in author lists ("A. Example", "Example, A.", "Example, Alex"),
    and its parts of 3 or more letters. Middle initials and accents are left to the pattern (_name_pattern)."""
    parts = name.split()
    first, last = parts[0], parts[-1]
    forms = [name, f"{preferred} {last}" if preferred else ""]
    if len(parts) > 1:
        forms += [
            f"{last}, {first}",
            f"{first[0]}. {last}",
            f"{last} {first[0]}.",
            f"{first} {last}",
            f"{last}, {first[0]}.",
        ]
    return forms + [part for part in (first, last, preferred) if len(part) >= 3]


def _header_name(latex: str) -> str:
    """The name at the top of a source (2 to 5 words of letters), or "" when there is none."""
    for match in HEADER_NAME.finditer(header_latex(latex)):
        if name := _name_words(plain_text(match[1] or match[2])):
            return name
    return ""


def _header_names(latex: str) -> list[str]:
    """The name at the top of a source as it was always read, each two-part name of plain words, then each other
    two-part name whose groups hold no command but LaTeX accent codes (as plain_text reads them), read as letters
    in one Unicode spelling. These come last, so every name read before is still read, in the same place."""
    names, accented = [_header_name(latex)], []
    for match in TWO_PART.finditer(header_latex(latex)):
        first, last = match[1] or match[3], match[2] or match[4]
        plain = PLAIN_GROUP.fullmatch(first) and PLAIN_GROUP.fullmatch(last)
        if plain and (name := _name_words(f"{first[1:-1]} {last[1:-1]}")):
            names.append(name)
        elif "\\" not in ACCENT.sub(r"\1", LETTER.sub(r"\1\2\3", first + last)):  # no command left
            accented.append(_name_words(unicodedata.normalize("NFC", plain_text(f"{first} {last}"))))
    return names + [name for name in accented if name]


def _name_words(text: str) -> str:
    """`text` as one name when it is 2 to 5 words of letters, else ""."""
    words = text.split()
    return " ".join(words) if 2 <= len(words) <= 5 and all(NAME_WORD.fullmatch(word) for word in words) else ""


def _name_pattern(text: str) -> re.Pattern:
    """Whole words in any case, with or without accents, and with any middle initials ("A. J. Li", "Li, A. J.")."""
    words = ["".join(map(_letter, word)) for word in _fold(text).split()]
    pattern = words[0]
    for before, word in pairwise(words):
        pattern += (r"(?:\s*[A-Z]\.)*\s*" if before.endswith(r"\.") else r"(?:\s+[A-Z]\.)*\s+") + word
    if pattern.endswith(r"\."):
        pattern += r"(?:\s*[A-Z]\.)*"
    return re.compile(rf"(?<!\w){pattern}(?!\w)", re.I)


@cache
def _letter(char: str) -> str:
    """A plain letter with its accented forms (e: [eéèêë...]), so "Jose" also finds "José"; anything else as it is."""
    if not (char.isascii() and char.isalpha()):
        return re.escape(char)
    forms = [other.lower() for other in LATIN if _fold(other).lower() == char.lower() and len(other.lower()) == 1]
    return f"[{char.lower()}{''.join(forms)}]"


def _fold(text: str) -> str:
    """Without accents: é -> e, ø -> o."""
    letters = unicodedata.normalize("NFKD", text.translate(STROKES))
    return "".join(char for char in letters if not unicodedata.combining(char))


def _phone_pattern(phone: str) -> re.Pattern:
    """The same last 10 digits with any spaces, dashes, dots or brackets between them, and an optional +1."""
    digits = _digits(phone)[-10:]
    return re.compile(rf"(?<![\w.])(?:\+?1[{SEPARATORS}]*)?\(?" + f"[{SEPARATORS}]*".join(digits) + r"(?![\w])")


def _link_pattern(link: str) -> re.Pattern:
    return re.compile(rf"(?<![\w/.])(?:https?://)?(?:www\.)?{re.escape(_link_core(link))}/?(?![\w/-])", re.I)


def _link_core(link: str) -> str:
    """The address without https://, www. and a final /, so all its spellings are the same link."""
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", link.strip(), flags=re.I).rstrip("/").lower()


def _is_phone(text: str) -> bool:
    return 10 <= len(_digits(text)) <= 15


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)
