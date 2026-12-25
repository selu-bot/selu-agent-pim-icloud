"""What a mail says, as text a reader can use.

Most mail that a shop, a booking system or a school platform sends has no
plain-text part, or one that only says "open this mail in a browser".  The
words are in the HTML part, between a long head of styles and a layout of
nested tables.  This module turns that part into its words, in reading
order, and keeps where its links lead: a link's words are followed by a
number (`Open the app [3]`) and the address stands under that number in
the list of links.

Nothing is fetched and no link is followed here.  The module knows
nothing about IMAP or iCloud.
"""

import re
from html.parser import HTMLParser
from typing import Optional

# How many links of one mail are listed.  A newsletter can carry hundreds.
MAX_LINKS = 60
# A link's address longer than this is not a link a mail really has.
MAX_URL_CHARS = 4000
# A link's words in the list of links.
MAX_LINK_WORDS = 120

_LINK_SCHEMES = ("http://", "https://", "mailto:", "tel:")
# Characters that are not shown: soft hyphens, zero-width characters and the
# invisible padding newsletters put behind their preview line.
_UNSEEN = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all|"
    r"max-height\s*:\s*0(px)?\s*(;|$)|font-size\s*:\s*0(px)?\s*(;|$)|opacity\s*:\s*0\s*(;|$)",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_MARKER = re.compile(r" ?\[\d+\]")
_GLUED = re.compile(r"(?<=\[\d)\](?=\w)|(?<=\[\d\d)\](?=\w)")
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
    "source", "track", "wbr",
}


def clean_url(raw: Optional[str]) -> str:
    """The address of a link as it can be opened, or "" when it is not one
    that leads anywhere (a place in the mail itself, a picture inside it,
    a script).  Line breaks and blanks a mail program put into a long
    address are taken out; `&amp;` was already read as `&` by the parser."""
    if not raw:
        return ""
    url = re.sub(r"\s*[\r\n\t]+\s*", "", raw).strip().strip("<>").strip()
    if url.startswith("//"):
        url = "https:" + url
    lowered = url.lower()
    if not lowered.startswith(_LINK_SCHEMES) or len(url) > MAX_URL_CHARS:
        return ""
    if lowered.startswith(("http://", "https://")):
        # A blank inside a web address is never meant.
        url = url.replace(" ", "%20")
        if len(url) <= len("https://"):
            return ""
    return url


def squeeze(text: str) -> str:
    """Text on one line: no invisible characters, one blank between words."""
    return " ".join(_UNSEEN.sub("", text.replace("\xa0", " ")).split())


def tidy(text: str) -> str:
    """Lines without trailing blanks and never more than one empty line."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", _UNSEEN.sub("", text.replace("\xa0", " ")))
    lines: list[str] = []
    for line in text.split("\n"):
        line = line.rstrip()
        if line or (lines and lines[-1]):
            lines.append(line)
    return "\n".join(lines).strip()


class _MailHtml(HTMLParser):
    """The words of a mail's HTML part and where its links lead."""

    SKIP = {"script", "style", "head", "title", "noscript", "template", "svg", "object", "iframe", "select"}
    BLOCK = {
        "p", "div", "section", "article", "header", "footer", "table", "tr", "ul", "ol",
        "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "dl", "dt", "dd",
        "center", "address", "figure", "figcaption", "caption", "tbody", "thead", "tfoot",
    }

    def __init__(self, hide: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        # Whether what the mail hides (`display:none`) is left out.
        self.hide = hide
        self.hid_something = False
        self.out: list[str] = []
        self.links: list[dict] = []
        self.links_omitted = 0
        self.pictures = 0
        self._numbers: dict[str, int] = {}
        self._skipping = 0
        # The element that hides what is in it, and how deep we are in
        # elements of the same name.
        self._hidden: Optional[list] = None
        # The link we are in: its address and where its words begin.
        self._link: Optional[tuple[str, int]] = None

    # ── tags ─────────────────────────────────────────────────────────────

    def handle_starttag(self, tag, attrs):
        if self._hidden is not None:
            if not self._ends_hidden(tag, starting=True):
                if tag == "table":
                    self._hidden[2] += 1
                elif tag == self._hidden[0] and tag not in _VOID:
                    self._hidden[1] += 1
                return
            self._hidden = None
        if tag in self.SKIP:
            self._skipping += 1
            return
        if self._skipping:
            return
        attributes = dict(attrs)
        if self.hide and tag not in _VOID and (
            "hidden" in attributes or _HIDDEN_STYLE.search(attributes.get("style") or "")
        ):
            # The element, how deep we are in elements of its name, and how
            # deep in tables that began inside it.
            self._hidden = [tag, 1, 0]
            self.hid_something = True
            return
        if tag == "a":
            self._close_link()
            url = clean_url(attributes.get("href"))
            if url:
                self._link = (url, len(self.out))
        elif tag == "img":
            self.pictures += 1
            words = squeeze(attributes.get("alt") or attributes.get("title") or "")
            if words:
                self.out.append(f" [{words}] " if self._link is None else f" {words} ")
            elif self._link is not None:
                self.out.append("\x00")  # a picture without words, inside a link
        elif tag == "br":
            self.out.append("\n")
        elif tag in self.BLOCK:
            self.out.append("\n")
            if tag == "li":
                self.out.append("- ")
        elif tag in ("td", "th"):
            self.out.append(" \x01 ")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self._hidden is not None:
            if self._ends_hidden(tag, starting=False):
                self._hidden = None
            elif tag == "table" and self._hidden[2]:
                self._hidden[2] -= 1
                return
            else:
                if tag == self._hidden[0]:
                    self._hidden[1] -= 1
                    if self._hidden[1] <= 0:
                        self._hidden = None
                return
        if tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif self._skipping:
            return
        elif tag == "a":
            self._close_link()
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skipping and self._hidden is None:
            self.out.append(re.sub(r"\s+", " ", data))

    def _ends_hidden(self, tag: str, starting: bool) -> bool:
        """Whether this tag ends a hidden element that was never closed.
        Mail HTML leaves out the end of cells, rows, paragraphs and list
        items; without this, one hidden cell would swallow the mail."""
        hidden, _, tables = self._hidden
        if tables:
            return False
        if hidden in ("td", "th"):
            return tag in ("td", "th", "tr") if starting else tag in ("tr", "table", "tbody")
        if hidden == "tr":
            return tag == "tr" if starting else tag in ("table", "tbody")
        if hidden == "p":
            return starting and tag in self.BLOCK
        if hidden == "li":
            return tag == "li" if starting else tag in ("ul", "ol")
        return False

    # ── links ────────────────────────────────────────────────────────────

    def _close_link(self) -> None:
        if self._link is None:
            return
        url, start = self._link
        self._link = None
        inside = "".join(self.out[start:])
        only_picture = "\x00" in inside
        words = squeeze(inside.replace("\x00", " ").replace("\x01", " "))
        if not words and only_picture:
            words = "picture"
            self.out.append(" [picture] ")
        if not words:
            words = url if len(url) <= MAX_LINK_WORDS else ""
            if words:
                self.out.append(f" {words} ")
        number = self._numbers.get(url)
        if number is None:
            if len(self.links) >= MAX_LINKS:
                self.links_omitted += 1
                return
            number = len(self.links) + 1
            self._numbers[url] = number
            self.links.append({"n": number, "text": words[:MAX_LINK_WORDS], "url": url})
        elif not self.links[number - 1]["text"] or self.links[number - 1]["text"] == "picture":
            # The same address again, this time with words.
            if words and words != "picture":
                self.links[number - 1]["text"] = words[:MAX_LINK_WORDS]
        # The number stands right behind the link's words, before the line
        # ends that a block inside the link began.
        ended_line = False
        while len(self.out) > start and not self.out[-1].replace("\x01", "").strip():
            ended_line = ended_line or "\n" in self.out[-1]
            self.out.pop()
        self.out.append(f" [{number}]")
        if ended_line:
            self.out.append("\n")

    def finish(self) -> str:
        self._close_link()
        lines = []
        for line in "".join(self.out).replace("\x00", "").split("\n"):
            # Cells of one row side by side; the empty ones of a layout
            # table leave nothing behind.
            cells = [squeeze(cell) for cell in line.split("\x01")]
            lines.append(_GLUED.sub("] ", " | ".join(cell for cell in cells if cell)))
        return tidy("\n".join(lines))


def _read(html: str, hide: bool) -> _MailHtml:
    parser = _MailHtml(hide)
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        # A mail's HTML may be broken anywhere; what was read so far counts.
        pass
    return parser


def html_to_text(html: str) -> dict:
    """An HTML mail as `text` (its words, each link's followed by its
    number), `links` (`n`, `text`, `url`), `links_omitted` (how many more
    there were than are listed) and `pictures` (how many it shows)."""
    parser = _read(html, hide=True)
    if parser.hid_something and len(words_only(parser.finish())) < 40:
        # Next to nothing is left: what the mail calls hidden is its text,
        # or an element it never closed took the rest with it.
        parser = _read(html, hide=False)
    return {
        "text": parser.finish(),
        "links": parser.links,
        "links_omitted": parser.links_omitted,
        "pictures": parser.pictures,
    }


def words_only(text: str) -> str:
    """Text without link numbers and addresses: what is left to read."""
    return squeeze(_URL.sub(" ", _MARKER.sub("", text)).replace("[picture]", " "))


def read_body(plain: str, html: str) -> dict:
    """The text of a mail from its plain-text and its HTML part.

    Returns `text`, `format` (`text`, `html` or `none`: which part the text
    is from), `links`, `links_omitted` and `pictures`.

    The plain-text part is the mail's text when it says what the mail
    says.  When there is none, or when it is a stand-in for the real mail
    ("If you cannot read this email, click here"), the text is made from
    the HTML part.  The links are those of the HTML part either way: a
    plain-text part often leaves them out.
    """
    plain = tidy(plain or "")
    seen = html_to_text(html) if html and html.strip() else None
    if seen is None:
        return {"text": plain, "format": "text" if plain else "none",
                "links": [], "links_omitted": 0, "pictures": 0}
    html_words = len(words_only(seen["text"]))
    plain_words = len(words_only(plain))
    # Half the words or fewer, and at least a good sentence missing.
    stand_in = plain_words * 2 < html_words and html_words - plain_words > 100
    if plain and not stand_in:
        return {"text": plain, "format": "text", "links": seen["links"],
                "links_omitted": seen["links_omitted"], "pictures": seen["pictures"]}
    if not seen["text"] and plain:
        return {"text": plain, "format": "text", "links": seen["links"],
                "links_omitted": seen["links_omitted"], "pictures": seen["pictures"]}
    return {"text": seen["text"], "format": "html" if seen["text"] else "none",
            "links": seen["links"], "links_omitted": seen["links_omitted"],
            "pictures": seen["pictures"]}


def snippet(plain: str, html: str, length: int = 200) -> str:
    """The first words of a mail, for a list of mails."""
    body = read_body(plain, html)
    return words_only(body["text"])[:length].strip()
