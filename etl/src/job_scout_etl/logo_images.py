"""Where a board's page, as HTML, shows the company's logo: the images an ATS marks as the logo
with a class of its own, then the page's `og:image`, which stands for it when shared. The class
is the image's own, or that of the link the image is in.
"""

from html.parser import HTMLParser


def urls(html: str, css_class: str) -> list[str]:
    """The `src` of each image marked with `css_class`, then the `og:image`, each once."""
    page = _Page(css_class)
    page.feed(html)
    page.close()
    return [url for url in dict.fromkeys([*page.marked, *page.shared]) if url]


class _Page(HTMLParser):
    def __init__(self, css_class: str) -> None:
        super().__init__(convert_charrefs=True)
        self._class = css_class
        self._in_marked_link = False
        self.marked: list[str] = []
        self.shared: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: (value or "").strip() for name, value in attrs}
        is_marked = self._class in given.get("class", "").split()
        if tag == "a":
            self._in_marked_link = is_marked
        elif tag == "img" and (is_marked or self._in_marked_link):
            self.marked.append(given.get("src", ""))
        elif tag == "meta" and given.get("property") == "og:image":
            self.shared.append(given.get("content", ""))

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._in_marked_link = False
