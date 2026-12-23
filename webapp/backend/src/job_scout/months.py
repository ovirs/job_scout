"""Calendar months in UTC, which use, costs and the Monthly Caps are counted by. A month is
written as its first day."""

from datetime import UTC, date, datetime


def month_of(at: datetime) -> date:
    """The calendar month `at` falls in."""
    return at.astimezone(UTC).date().replace(day=1)


def next_month(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def start(day: date) -> datetime:
    """When the day begins: a month's first day, and so the month."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)
