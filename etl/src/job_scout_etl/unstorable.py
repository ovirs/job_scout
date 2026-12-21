"""Characters the webapp cannot store, which JSON can escape, so a search provider's answer can
carry them: a surrogate without its pair (half an emoji, as when a title is cut in the middle
of one), which no request can encode, and NUL, which Postgres refuses.
"""

import re

# Python holds a paired surrogate as the one character it encodes, so any left is unpaired
_UNSTORABLE = re.compile(r"[\x00\ud800-\udfff]")


def is_in(text: str) -> bool:
    return _UNSTORABLE.search(text) is not None


def left_out_of(text: str) -> str:
    """The text without its unstorable characters."""
    return _UNSTORABLE.sub("", text)
