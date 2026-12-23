"""How often Discovery searches: a frequency set on each Target Title, each ATS and each Search
Provider. For each combination of the three the least frequent wins, and off always wins."""

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

type Frequency = Literal["off", "weekly", "every_3_days", "daily"]

# In the order the user is offered them: off first, then from the least frequent
FREQUENCIES: tuple[Frequency, ...] = ("off", "weekly", "every_3_days", "daily")

# The UTC days between two runs at each frequency, off aside
DAYS: dict[Frequency, int] = {"weekly": 7, "every_3_days": 3, "daily": 1}


def every(frequencies: Iterable[Frequency]) -> int | None:
    """The UTC days between two runs of a combination set at each of the frequencies: the
    least frequent wins. None when any of them is off, so it never runs."""
    days = []
    for frequency in frequencies:
        if frequency == "off":
            return None
        days.append(DAYS[frequency])
    return max(days, default=None)


class FrequencySave(BaseModel):
    """How often Discovery is to search, as a request sets it."""

    frequency: Frequency = Field(examples=["daily"])
