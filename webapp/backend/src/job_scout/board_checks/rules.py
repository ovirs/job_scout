"""The rules of Discovery's rejection gate that need no model: a test board, and agency
wording. The phrases and shares were chosen on labelled real boards (#102)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from job_scout.job_postings.domain import PulledPosting
from job_scout.watchlist.gate import Rule

# What the slug of a board an ATS keeps for demonstrations or tests contains
TEST_SLUGS = ("demo", "sandbox", "test")
TEST_WORDING = "testing environment"

# Phrases that speak of one specific client, as an agency placing candidates does. An
# employer's boilerplate about agencies ("if contacted by a recruiting agency") is not among
# them. Matched on text with its whitespace collapsed.
AGENCY_PHRASES = re.compile(
    r"\bour client (is|has|seeks|needs)\b"
    r"|\babout (our|the) client\b"
    r"|\bclient of ours\b"
    r"|\bon behalf of (a|an|one of our) (partner|client|customer)"
    r"|\bconfidential client\b"
    r"|\bcorp[- ]to[- ]corp\b|\bc2c\b"
    r"|\bcontract[- ]to[- ]hire\b"
    r"|\bthis (position|role|job|opening) is (posted|listed|advertised) (by|on behalf)\b"
    r"|\bour (hiring )?partner (is|are) (looking|seeking|hiring)\b"
    r"|\bwe are (a|an) (leading )?(staffing|recruiting|recruitment) (firm|agency|company)\b",
    re.IGNORECASE,
)

# A board speaks as an agency once this share of its descriptions does, and this many
AGENCY_PERCENT = 15
AGENCY_POSTINGS = 3


@dataclass(frozen=True)
class Broken:
    """The rule a board broke, and what broke it, as the user reads it."""

    rule: Rule
    finding: str


def broken_by(ats_board: str, postings: Sequence[PulledPosting]) -> Broken | None:
    """The first rule the board breaks, if any."""
    slug = ats_board.lower()
    for word in TEST_SLUGS:
        if word in slug:
            return Broken("test_board", f'the board\'s name contains "{word}"')
    descriptions = [" ".join(each.description.split()) for each in postings if each.description]
    if any(TEST_WORDING in description.lower() for description in descriptions):
        return Broken("test_board", f'a description mentions a "{TEST_WORDING}"')
    found = [match for each in descriptions if (match := AGENCY_PHRASES.search(each))]
    enough = len(found) * 100 >= AGENCY_PERCENT * len(descriptions)
    if len(found) >= AGENCY_POSTINGS and enough:
        return Broken(
            "agency_wording",
            f"{len(found)} of {len(descriptions)} descriptions speak as an agency placing"
            f' candidates does, such as "{found[0].group()}"',
        )
    return None
