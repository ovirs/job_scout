"""The `Compensation` section an adapter appends to a posting's description when its ATS gives
structured pay (Ashby's compensation tiers, Lever's salary range, Workday's base salary), so
that the pay is in the text Extraction, the Evaluation, Deal Breakers and Evidence Match read.
The ATS's own fields stay in the raw payload; the salary ranges are still extracted from the
text, the same way for every posting (ADR 0003).

The section reads like a converted description: a heading block, then the pay as one line,
or one `- ` line each when there are several (such as one per pay zone).
"""

import math
from collections.abc import Sequence
from decimal import Decimal

from job_scout_etl import unstorable

HEADING = "Compensation"


def appended(description: str, pay: Sequence[str]) -> str:
    """The description with a `Compensation` section of `pay` after it, or unchanged when
    there is no pay to show."""
    lines = [" ".join(unstorable.left_out_of(text).split()) for text in pay]
    lines = [line for line in lines if line]
    if not lines:
        return description
    body = lines[0] if len(lines) == 1 else "\n".join(f"- {line}" for line in lines)
    section = f"{HEADING}\n\n{body}"
    return f"{description}\n\n{section}" if description else section


def pay_range(
    minimum: float | None,
    maximum: float | None,
    *,
    currency: str | None = None,
    per: str | None = None,
) -> str | None:
    """A range of pay as text, such as `USD 150,000 – 200,000 per year`, `from USD 150,000`,
    or `up to EUR 30 per hour`; None when neither end is known. `per` is the interval, such
    as `year` or `2 weeks`."""
    low, high = _amount(minimum), _amount(maximum)
    unit = f"{currency.strip()} " if currency and currency.strip() else ""
    if low is not None and high is not None:
        amounts = f"{unit}{low}" if low == high else f"{unit}{low} – {high}"
    elif low is not None:
        amounts = f"from {unit}{low}"
    elif high is not None:
        amounts = f"up to {unit}{high}"
    else:
        return None
    return f"{amounts} per {per}" if per else amounts


def _amount(value: float | None) -> str | None:
    """An amount as text, grouped in thousands, with every decimal the ATS gave and no
    trailing zeros: `150,000`, `0.5`, `0.0025`."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    # As the JSON wrote it, never rounded: a small share of equity is a few thousandths
    amount = Decimal(str(value))
    if amount == amount.to_integral_value():
        return f"{int(amount):,}"
    return f"{amount:,f}".rstrip("0").rstrip(".")
