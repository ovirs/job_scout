"""Finding the way around Settings in the browser tests."""

from playwright.async_api import Locator, Page

# Each section of Settings: what the bar calls it, by its place in the address
SECTIONS = {
    "discover": "Discover",
    "screen": "Screen",
    "read": "Read",
    "evaluate": "Evaluate",
    "write": "Write",
    "accounts": "Accounts",
    "models": "Models and prices",
}


def section_entry(page: Page, name: str) -> Locator:
    """The section's entry in the bar of Settings, whatever it is marked with."""
    section = next(each for each, named in SECTIONS.items() if named == name)
    bar = page.get_by_role("navigation", name="Settings")
    return bar.locator(f"a[href='#/settings/{section}']")
