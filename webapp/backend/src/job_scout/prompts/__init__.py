"""The prompts the app sends to the LLM, one file per step.

Each file starts with a header naming its version, which every LLM-produced
record stores. Change a prompt's text and bump its version together.
"""

from dataclasses import dataclass
from importlib.resources import files


@dataclass(frozen=True)
class Prompt:
    version: str
    text: str


def load(name: str) -> Prompt:
    source = (files(__package__) / f"{name}.md").read_text(encoding="utf-8")
    _, header, text = source.split("---\n", 2)
    key, _, version = header.strip().partition(": ")
    if key != "version" or not version:
        raise ValueError(f"Prompt {name!r} must start with a 'version: ...' header")
    return Prompt(version=version, text=text.strip())


def tagged(tag: str, text: str) -> str:
    """A block of a prompt: the text, stripped, between an opening and a closing tag."""
    return f"<{tag}>\n{text.strip()}\n</{tag}>"


def without_section(prompt: Prompt, heading: str, *, version_prefix: str) -> Prompt:
    """The prompt cut before its section of that heading, which runs to its end, in a version
    of its own that follows the prompt's: a change to the prompt changes this one too."""
    text, found, _ = prompt.text.partition(f"\n\n{heading}\n")
    if not found:
        raise ValueError(f"The prompt has no section {heading!r} to leave out")
    return Prompt(version=f"{version_prefix}{prompt.version}", text=text.strip())


MANUAL_ENTRY_EXTRACTION = load("manual-entry-extraction")
# A Pipeline posting's facts are read as a Manual Entry's are; its Envelope came from the ATS
PIPELINE_EXTRACTION = without_section(
    MANUAL_ENTRY_EXTRACTION, "MANUAL ENTRY ONLY", version_prefix="pipeline-"
)
EVALUATION = load("evaluation")
COVER_LETTER = load("cover-letter")
LOCATION_SEARCH_WORDS = load("location-search-words")
