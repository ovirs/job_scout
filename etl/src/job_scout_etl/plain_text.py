"""Plain text from an ATS's HTML description, which every adapter submits as the posting's
`description`: the whole of it, never shortened and never stripped of boilerplate.

Entities are unescaped. Blocks (paragraphs, headings, divisions, a table's rows) are
separated by a blank line (`\\n\\n`), so a heading is kept as a block of its own. A list is one
block: each item a line of its own after `- ` (or its number, in an ordered list), indented
two spaces for each list it is nested in. A `<br>` breaks a line. Inline markup (bold, links,
spans) is dropped and its text kept, whitespace collapsed as a browser would, except in
preformatted text. Scripts, styles and comments are left out, and so are characters that
cannot be stored (see `unstorable`).
"""

import re
from html.parser import HTMLParser

from job_scout_etl import unstorable

# Elements that make a block of their own
_BLOCKS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "caption",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "main",
        "nav",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "tfoot",
        "thead",
        "tr",
    }
)

_LISTS = frozenset({"ul", "ol"})

# A table's cells, kept apart by a space
_CELLS = frozenset({"td", "th"})

# Elements whose content is not text: the tags inside them are ignored too
_HIDDEN = frozenset({"head", "noscript", "script", "style", "template", "title"})

# What a document's head holds. Any other element ends a head left open, as a browser reads it
_IN_HEAD = frozenset({"base", "link", "meta", "noscript", "script", "style", "template", "title"})

# Whitespace as HTML collapses it, non-breaking spaces included, so that text reads the same
# however the ATS spaced it
_SPACES = re.compile(r"[ \t\n\r\f\v\u00a0\u2007\u202f]+")

_INDENT = "  "


def from_html(html: str) -> str:
    """The plain text of `html`, with no blank line or space at its start or end."""
    parser = _Text()
    parser.feed(unstorable.left_out_of(html))
    parser.close()
    return parser.text()


class _List:
    """A list being read."""

    def __init__(self, *, ordered: bool) -> None:
        self.ordered = ordered
        self.items = 0


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._blocks: list[str] = []  # finished blocks
        self._lines: list[str] = []  # finished lines of the block being read
        self._line: list[str] = []  # the text of the line being read, in pieces
        self._marker: str | None = None  # an item's marker, waiting for the item's text
        self._lists: list[_List] = []  # the lists open, the innermost last
        self._hidden: list[str] = []  # the elements open whose content is not text
        self._pre = 0  # how deep inside preformatted text

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._end_head_before(tag)
        if tag in _HIDDEN:
            self._hidden.append(tag)
        elif self._hidden:
            return
        elif tag == "br":
            self._end_line()
        elif tag in _LISTS:
            self._end_block_or_line()
            self._lists.append(_List(ordered=tag == "ol"))
        elif tag == "li":
            self._end_line()
            if self._lists:
                innermost = self._lists[-1]
                innermost.items += 1
                marker = f"{innermost.items}." if innermost.ordered else "-"
            else:
                marker = "-"
            self._marker = _INDENT * max(0, len(self._lists) - 1) + marker + " "
        elif tag in _CELLS:
            self._line.append(" ")
        elif tag in _BLOCKS:
            self._end_block_or_line()
            if tag == "pre":
                self._pre += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # `<br/>`, `<hr/>`; any other element opened and closed at once holds nothing
        self._end_head_before(tag)
        if tag in ("br", "hr") and not self._hidden:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._hidden:
            # Closes it, and whatever was left open inside it
            del self._hidden[len(self._hidden) - 1 - self._hidden[::-1].index(tag) :]
        elif self._hidden or tag in _HIDDEN:
            return
        elif tag in _LISTS:
            self._end_line()
            self._marker = None  # an item left empty
            if self._lists:
                self._lists.pop()
            self._end_block_or_line()
        elif tag == "li":
            self._end_line()
            self._marker = None
        elif tag in _BLOCKS:
            self._end_block_or_line()
            if tag == "pre":
                self._pre = max(0, self._pre - 1)

    def handle_data(self, data: str) -> None:
        if self._hidden[-1:] == ["head"] and data.strip():
            self._hidden.pop()  # text ends a head left open, as a browser reads it
        if self._hidden:
            return
        if not self._pre:
            self._line.append(_SPACES.sub(" ", data))
            return
        first, *rest = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self._line.append(first)
        for line in rest:
            self._end_line(keep_blank=True)
            self._line.append(line)

    def _end_head_before(self, tag: str) -> None:
        """A head left open ends where an element that is not a head's begins directly in it.
        Inside a head's own element (its title, a template) a tag is that element's, and the
        head stays."""
        if self._hidden[-1:] == ["head"] and tag not in _IN_HEAD:
            self._hidden.pop()

    def text(self) -> str:
        self._end_block()
        return "\n\n".join(self._blocks)

    def _end_line(self, *, keep_blank: bool = False) -> None:
        """End the line being read. A line with no text is dropped, unless `keep_blank`
        (a blank line inside preformatted text, once the text has begun)."""
        raw = "".join(self._line)
        self._line = []
        text = raw.rstrip() if self._pre else _SPACES.sub(" ", raw).strip()
        if not text.strip():
            if keep_blank and self._lines:
                self._lines.append("")
            return
        if self._marker is not None:
            text = self._marker + text.lstrip()
            self._marker = None
        elif self._lists:
            # More of an item, after a line break or a nested list: under its text
            text = _INDENT * len(self._lists) + text.lstrip()
        self._lines.append(text)

    def _end_block(self) -> None:
        """End the block being read; one with no text is dropped."""
        self._end_line()
        while self._lines and not self._lines[-1]:
            self._lines.pop()
        if self._lines:
            self._blocks.append("\n".join(self._lines))
        self._lines = []

    def _end_block_or_line(self) -> None:
        """A block ends the block being read, except inside a list, which stays one block:
        there it only ends the line."""
        if self._lists:
            self._end_line()
        else:
            self._end_block()
