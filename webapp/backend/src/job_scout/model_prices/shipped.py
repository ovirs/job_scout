"""The price table that ships with the app: what each Provider's price page listed for its
current text models, and for the Decisions models Screening may call, on `CHECKED_ON`.

Prices are in dollars per million tokens, at each Provider's standard rate, with no batch,
fast or regional rate. To update them, check each page in `SOURCES`, change the table and its
date. Give a price that changed the date it starts, after the one it replaces, rather than
replace that: calls from before costs were kept are priced by this table, whenever the app is
upgraded. Never take a model out: one with a price always keeps having one.

- Where a page prices long prompts apart (over 100,000 tokens on Claude Haiku 5.5, 200,000 on
  Gemini 3.1 Pro and 272,000 on OpenAI's), the table has the short prompts' price: the app's
  own prompts, a posting and the User Inputs, are far below.
- Cache writes are Anthropic's for 5 minutes and OpenAI's for 30, which are what the adapters
  ask for or get. Where a page lists no price for reading or writing the cache, those tokens
  are billed as any other input, so the input price stands in.
- A price the page announces for a later date is listed with the date it starts.
- Moving names, such as `gemini-flash-latest`, are left out: what they cost changes with the
  model behind them. So are models a page gives no paid price for, and retired ones.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from job_scout.llm.interface import Provider, Usage

CHECKED_ON = date(2026, 12, 23)

SOURCES: dict[Provider, str] = {
    "anthropic": "https://platform.claude.com/docs/en/about-claude/pricing",
    "openai": "https://developers.openai.com/api/docs/pricing",
    "google": "https://ai.google.dev/gemini-api/docs/pricing",
}

# Prices are per million tokens
PER_TOKEN = Decimal("0.000001")


@dataclass(frozen=True)
class Price:
    """What a model charges, in dollars per million tokens."""

    input: Decimal
    cache_read: Decimal
    cache_write: Decimal
    output: Decimal

    def cost(self, usage: Usage) -> Decimal:
        """What the tokens cost, in dollars, to the last digit. Cache writes the Provider did
        not count are among the input it did."""
        return PER_TOKEN * (
            usage.input_tokens * self.input
            + usage.cache_read_tokens * self.cache_read
            + (usage.cache_write_tokens or 0) * self.cache_write
            + usage.output_tokens * self.output
        )


@dataclass(frozen=True)
class DatedPrice:
    """A price, when it starts, None for one that always held before the next, and when it
    ends, None for one that holds until the next starts, if any does."""

    price: Price
    starts_at: datetime | None = None
    ends_at: datetime | None = None


# A model's prices, the earliest first. A shipped model's first has no start, so that it has
# one at any time.
type Schedule = tuple[DatedPrice, ...]


def _price(input: str, cache_read: str, cache_write: str, output: str) -> Price:
    return Price(Decimal(input), Decimal(cache_read), Decimal(cache_write), Decimal(output))


def _always(input: str, cache_read: str, cache_write: str, output: str) -> Schedule:
    return (DatedPrice(_price(input, cache_read, cache_write, output)),)


_NEW_YEAR = datetime(2027, 1, 1, tzinfo=UTC)
_PAID_GEMINI_4_CACHE_WRITES = datetime(2027, 1, 12, tzinfo=UTC)


def _gemini_4(input: str, cache_read: str, cache_write_later: str, output: str) -> Schedule:
    """Gemini 4 models write their cache at the input price until they charge 1.25 times it."""
    return (
        DatedPrice(_price(input, cache_read, input, output)),
        DatedPrice(
            _price(input, cache_read, cache_write_later, output), _PAID_GEMINI_4_CACHE_WRITES
        ),
    )


# Half price until the end of 2026
_GEMINI_FLASH: Schedule = (
    DatedPrice(_price("0.75", "0.075", "0.75", "3.75")),
    DatedPrice(_price("1.50", "0.15", "1.50", "7.50"), _NEW_YEAR),
)

# Each model's input, cache read, cache write and output price
SHIPPED: dict[tuple[Provider, str], Schedule] = {
    ("anthropic", "claude-fable-5-2"): _always("8", "0.20", "10", "40"),
    ("anthropic", "claude-fable-5-1"): _always("10", "0.25", "12.50", "50"),
    ("anthropic", "claude-fable-5"): _always("10", "1", "12.50", "50"),
    ("anthropic", "claude-opus-5-6"): _always("4", "0.20", "5", "20"),
    ("anthropic", "claude-opus-5-5"): _always("4", "0.20", "5", "20"),
    ("anthropic", "claude-opus-5"): _always("5", "0.50", "6.25", "25"),
    ("anthropic", "claude-opus-4-8"): _always("5", "0.50", "6.25", "25"),
    ("anthropic", "claude-opus-4-7"): _always("5", "0.50", "6.25", "25"),
    ("anthropic", "claude-opus-4-6"): _always("5", "0.50", "6.25", "25"),
    ("anthropic", "claude-opus-4-5"): _always("5", "0.50", "6.25", "25"),
    ("anthropic", "claude-sonnet-5-6"): _always("2", "0.10", "2.50", "10"),
    ("anthropic", "claude-sonnet-5-5"): _always("2", "0.10", "2.50", "10"),
    ("anthropic", "claude-sonnet-5"): _always("2", "0.20", "2.50", "10"),
    ("anthropic", "claude-sonnet-4-6"): _always("3", "0.30", "3.75", "15"),
    ("anthropic", "claude-haiku-5-5"): _always("0.10", "0.01", "0.125", "0.50"),
    ("anthropic", "claude-haiku-4-5"): _always("1", "0.10", "1.25", "5"),
    ("openai", "gpt-6.3-astra"): _always("8", "0.40", "10", "40"),
    ("openai", "gpt-6.2-astra"): _always("8", "0.40", "10", "40"),
    ("openai", "gpt-6-astra"): _always("10", "1", "12.50", "50"),
    ("openai", "gpt-6.2-sol"): _always("2", "0.10", "2.50", "10"),
    ("openai", "gpt-6.1-sol"): _always("2", "0.10", "2.50", "10"),
    ("openai", "gpt-6-sol"): _always("2", "0.20", "2.50", "10"),
    ("openai", "gpt-6.1-terra"): _always("1", "0.05", "1.25", "5"),
    ("openai", "gpt-6-luna"): _always("0.10", "0.01", "0.125", "0.50"),
    ("openai", "gpt-5.6-sol"): _always("5", "0.50", "6.25", "30"),
    ("openai", "gpt-5.6-terra"): _always("2", "0.20", "2.50", "12"),
    ("openai", "gpt-5.6-luna"): _always("0.20", "0.02", "0.25", "1.20"),
    ("openai", "gpt-5.5"): _always("5", "0.50", "5", "30"),
    ("openai", "gpt-5.5-pro"): _always("30", "30", "30", "180"),
    ("openai", "gpt-5.4"): _always("2.50", "0.25", "2.50", "15"),
    ("openai", "gpt-5.4-pro"): _always("30", "30", "30", "180"),
    ("openai", "gpt-5.4-mini"): _always("0.75", "0.075", "0.75", "4.50"),
    ("openai", "gpt-5.4-nano"): _always("0.20", "0.02", "0.20", "1.25"),
    ("openai", "gpt-5.2"): _always("1.75", "0.175", "1.75", "14"),
    ("openai", "gpt-5.2-pro"): _always("21", "21", "21", "168"),
    ("openai", "gpt-5.1"): _always("1.25", "0.125", "1.25", "10"),
    ("openai", "gpt-4.1"): _always("2", "0.50", "2", "8"),
    ("openai", "gpt-4.1-mini"): _always("0.40", "0.10", "0.40", "1.60"),
    ("openai", "gpt-4o"): _always("2.50", "1.25", "2.50", "10"),
    ("openai", "gpt-4o-mini"): _always("0.15", "0.075", "0.15", "0.60"),
    ("google", "gemini-4-carbon"): _gemini_4("4", "0.20", "5", "20"),
    ("google", "gemini-4-neon"): _gemini_4("3", "0.15", "3.75", "15"),
    ("google", "gemini-helium"): _gemini_4("1.50", "0.075", "1.875", "7.50"),
    ("google", "gemini-4-hydrogen"): _gemini_4("1.50", "0.075", "1.875", "7.50"),
    ("google", "gemini-3.8-flash"): _GEMINI_FLASH,
    ("google", "gemini-3.6-flash"): _GEMINI_FLASH,
    ("google", "gemini-3.5-flash-lite"): _always("0.30", "0.03", "0.30", "2.50"),
    ("google", "gemini-3.1-pro-preview"): _always("2", "0.20", "2", "12"),
    ("google", "gemini-3.1-pro-preview-customtools"): _always("2", "0.20", "2", "12"),
    ("google", "gemini-3.1-flash-lite"): _always("0.25", "0.025", "0.25", "1.50"),
    ("google", "gemini-3-flash-preview"): _always("0.50", "0.05", "0.50", "3"),
    ("google", "gemini-2.5-flash-lite"): _always("0.10", "0.01", "0.10", "0.40"),
    # The Decisions models: their output is free, and they have no cache
    ("google", "gemini-decision-2"): _always("0.10", "0.10", "0.10", "0"),
    ("google", "gemini-decision-1"): _always("0.10", "0.10", "0.10", "0"),
}
