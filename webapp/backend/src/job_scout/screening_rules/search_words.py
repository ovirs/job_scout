"""What the LLM writes for an Acceptable Location: the plain search words Discovery pairs
with each Target Title. The user may write or edit them too; either way there are at most
`MAX_SEARCH_WORDS`, with no repeats."""

from collections.abc import Iterable

from pydantic import BaseModel, Field

from job_scout.llm.interface import Failure, Outcome

MAX_SEARCH_WORDS = 2


class LocationSearchWords(BaseModel):
    """The LLM's answer: one or two plain words, as job postings write the place."""

    search_words: list[str] = Field(min_length=1, max_length=MAX_SEARCH_WORDS)


def tidied(words: Iterable[str]) -> list[str]:
    """The words stripped, in order, less blanks and repeats (ignoring case)."""
    kept: list[str] = []
    for word in words:
        word = word.strip()
        if word and word.casefold() not in {seen.casefold() for seen in kept}:
            kept.append(word)
    return kept


def check(outcome: Outcome[LocationSearchWords]) -> Outcome[LocationSearchWords]:
    """The LLM's words tidied; an answer with none left is malformed."""
    result = outcome.result
    if isinstance(result, Failure):
        return outcome
    words = tidied(result.search_words)
    checked: LocationSearchWords | Failure = (
        LocationSearchWords(search_words=words)
        if words
        else Failure("malformed", "The answer held no search word")
    )
    return Outcome(
        result=checked,
        provider=outcome.provider,
        model=outcome.model,
        prompt_version=outcome.prompt_version,
    )
