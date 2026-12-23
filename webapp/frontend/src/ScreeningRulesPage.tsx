import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  getCurrentScreeningRulesOptions,
  getCurrentScreeningRulesQueryKey,
  getScreeningQueryKey,
  saveScreeningRulesMutation,
  saveTargetTitleFrequencyMutation,
  writeSearchWordsAgainMutation,
} from './api/@tanstack/react-query.gen'
import type {
  AcceptableLocationRead,
  ScreeningRulesRead,
  ScreeningRulesSave,
  TargetTitleRead,
} from './api/types.gen'
import { age } from './age'
import { FrequencyPicker } from './FrequencyPicker'
import { refusal } from './refusal'
import { Loading, Working } from './Waiting'

type FocusDraft = { centres_on: string; is_not: string }

type TitleDraft = {
  key: string
  id: number | null
  title: string
  focuses: FocusDraft[]
}

/** `search_words` holds the user's own words; null leaves them to the app: the ones stored
 * while the location reads the same, or new ones the LLM writes on save. */
type LocationDraft = {
  key: string
  id: number | null
  location: string
  search_words: string[] | null
}

type Draft = { titles: TitleDraft[]; locations: LocationDraft[] }

const MAX_SEARCH_WORDS = 2

let nextKey = 0
const newKey = () => `new-${nextKey++}`

function draftOf(rules: ScreeningRulesRead | null): Draft {
  return {
    titles: (rules?.target_titles ?? []).map((entry) => ({
      key: `title-${entry.id}`,
      id: entry.id,
      title: entry.title,
      focuses: entry.focuses.map((focus) => ({
        centres_on: focus.centres_on,
        is_not: focus.is_not ?? '',
      })),
    })),
    locations: (rules?.acceptable_locations ?? []).map((entry) => ({
      key: `location-${entry.id}`,
      id: entry.id,
      location: entry.location,
      search_words: null,
    })),
  }
}

function toSave(draft: Draft): ScreeningRulesSave {
  return {
    target_titles: draft.titles.map((entry) => ({
      id: entry.id,
      title: entry.title,
      focuses: entry.focuses.map((focus) => ({
        centres_on: focus.centres_on,
        is_not: focus.is_not.trim() === '' ? null : focus.is_not,
      })),
    })),
    acceptable_locations: draft.locations.map((entry) => ({
      id: entry.id,
      location: entry.location,
      search_words:
        entry.search_words === null
          ? null
          : entry.search_words.map((word) => (word ?? '').trim()).filter((word) => word !== ''),
    })),
  }
}

function writingWords(location: AcceptableLocationRead): boolean {
  const status = location.search_words_run?.status
  return location.search_words === null && (status === 'queued' || status === 'running')
}

/** Keeps the rules a save answered with. A read of the rules still under way would answer with
 * the version it read, older than these, so it is called off first. */
async function keepCurrent(queryClient: QueryClient, rules: ScreeningRulesRead) {
  const queryKey = getCurrentScreeningRulesQueryKey()
  await queryClient.cancelQueries({ queryKey })
  queryClient.setQueryData(queryKey, rules)
}

/** The Target Titles and Acceptable Locations the user wants, saved together as one version. */
export function ScreeningRulesPage() {
  const queryClient = useQueryClient()
  const current = useQuery({
    ...getCurrentScreeningRulesOptions(),
    // Search words are written in the background, and stored as a new version
    refetchInterval: (query) =>
      query.state.data?.acceptable_locations.some(writingWords) ? 1000 : false,
  })
  // Null until the user changes something: the current version shows as it is
  const [draft, setDraft] = useState<Draft | null>(null)
  const save = useMutation({
    ...saveScreeningRulesMutation(),
    onSuccess: async (rules) => {
      await keepCurrent(queryClient, rules)
      // Usable rules let Screening run, and new ones put postings back to be screened
      void queryClient.invalidateQueries({ queryKey: getScreeningQueryKey() })
      setDraft(null)
    },
  })

  if (current.isPending) return <ScreeningRulesHeading loading />
  if (current.isError) {
    return (
      <>
        <ScreeningRulesHeading />
        <p role="alert">Could not load the Screening Rules.</p>
      </>
    )
  }

  const rules = current.data
  const shown = draft ?? draftOf(rules)
  const saved = new Map(rules?.acceptable_locations.map((entry) => [entry.id, entry]))
  const edit = (change: (draft: Draft) => Draft) => setDraft(change(shown))

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    save.mutate({ body: toSave(shown) })
  }

  return (
    <>
      <ScreeningRulesHeading />
      {rules ? (
        <p>
          Version {rules.number}, saved {age(rules.created_at)}.
        </p>
      ) : (
        <p>No Screening Rules yet.</p>
      )}
      <form onSubmit={submit}>
        <TargetTitlesSection draft={shown} rules={rules} edit={edit} />
        <LocationsSection draft={shown} saved={saved} edit={edit} />
        <div className="actions">
          <button
            type="submit"
            disabled={draft === null || save.isPending}
            aria-busy={save.isPending}
          >
            {save.isPending ? 'Saving…' : 'Save'}
          </button>
          <button
            type="button"
            disabled={draft === null || save.isPending}
            onClick={() => {
              save.reset()
              setDraft(null)
            }}
          >
            Discard changes
          </button>
        </div>
        {save.isError && (
          <p role="alert">
            {refusal(save.error) ?? 'Could not save the Screening Rules. Try again.'}
          </p>
        )}
      </form>
    </>
  )
}

function ScreeningRulesHeading({ loading = false }: { loading?: boolean }) {
  return (
    <>
      <h2>Screening Rules</h2>
      <p>
        What you want, stated once: Discovery searches for it, and Screening checks every pulled Job
        Posting against it before it is evaluated. Every save is a new version. How often each
        Target Title is searched for is saved as soon as you change it, and is no new version.
      </p>
      {loading && <Loading />}
    </>
  )
}

type Edit = (change: (draft: Draft) => Draft) => void

function TargetTitlesSection({
  draft,
  rules,
  edit,
}: {
  draft: Draft
  rules: ScreeningRulesRead | null
  edit: Edit
}) {
  const saved = new Map(rules?.target_titles.map((entry) => [entry.id, entry]))
  const change = (key: string, update: (entry: TitleDraft) => TitleDraft) =>
    edit((d) => ({
      ...d,
      titles: d.titles.map((entry) => (entry.key === key ? update(entry) : entry)),
    }))

  return (
    <section aria-label="Target Titles">
      <h3>Target Titles</h3>
      <p className="hint">
        Job titles as boards write them, such as Staff Software Engineer. A broad title can have
        Focuses: what the work must centre on, and what it must not be. A posting fits when it fits
        any of them.
      </p>
      {draft.titles.length === 0 && <p className="missing">No Target Titles yet.</p>}
      {draft.titles.length > 0 && (
        <ul className="rows">
          {draft.titles.map((entry) => (
            <li key={entry.key} aria-label={entry.title || 'New Target Title'}>
              <label>
                Target Title
                <input
                  required
                  placeholder="Staff Software Engineer"
                  value={entry.title}
                  onChange={(event) =>
                    change(entry.key, (e) => ({ ...e, title: event.target.value }))
                  }
                />
              </label>
              <TitleFrequency saved={entry.id === null ? undefined : saved.get(entry.id)} />
              {entry.focuses.map((focus, index) => (
                <fieldset key={index} className="panel" aria-label={`Focus ${index + 1}`}>
                  <label>
                    The work centres on
                    <input
                      required
                      placeholder="backend work on APIs and data services"
                      value={focus.centres_on}
                      onChange={(event) =>
                        change(entry.key, (e) => ({
                          ...e,
                          focuses: e.focuses.map((f, i) =>
                            i === index ? { ...f, centres_on: event.target.value } : f,
                          ),
                        }))
                      }
                    />
                  </label>
                  <label>
                    It is not (optional, but it sharpens the Focus)
                    <input
                      placeholder="a specialized subfield such as infrastructure or machine learning"
                      value={focus.is_not}
                      onChange={(event) =>
                        change(entry.key, (e) => ({
                          ...e,
                          focuses: e.focuses.map((f, i) =>
                            i === index ? { ...f, is_not: event.target.value } : f,
                          ),
                        }))
                      }
                    />
                  </label>
                  <div className="actions">
                    <button
                      type="button"
                      onClick={() =>
                        change(entry.key, (e) => ({
                          ...e,
                          focuses: e.focuses.filter((_, i) => i !== index),
                        }))
                      }
                    >
                      Remove Focus
                    </button>
                  </div>
                </fieldset>
              ))}
              <div className="actions">
                <button
                  type="button"
                  onClick={() =>
                    change(entry.key, (e) => ({
                      ...e,
                      focuses: [...e.focuses, { centres_on: '', is_not: '' }],
                    }))
                  }
                >
                  Add Focus
                </button>
                <button
                  type="button"
                  onClick={() =>
                    edit((d) => ({ ...d, titles: d.titles.filter((e) => e.key !== entry.key) }))
                  }
                >
                  Remove Target Title
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="actions">
        <button
          type="button"
          onClick={() =>
            edit((d) => ({
              ...d,
              titles: [
                ...d.titles,
                { key: newKey(), id: null, title: '', focuses: [] },
              ],
            }))
          }
        >
          Add Target Title
        </button>
      </div>
    </section>
  )
}

/** How often Discovery searches for a saved Target Title, saved as soon as it is changed: no new
 * version, and nothing is screened again. A new title is searched for daily once saved. */
function TitleFrequency({ saved }: { saved: TargetTitleRead | undefined }) {
  const queryClient = useQueryClient()
  const save = useMutation({
    ...saveTargetTitleFrequencyMutation(),
    // Only this title's frequency changes: the answer may come after a newer version was
    // saved, which must not be replaced by the version it read. A read of the rules under way
    // would answer with the frequency it read, so it is called off first.
    onSuccess: async (_, { path, body }) => {
      const queryKey = getCurrentScreeningRulesQueryKey()
      await queryClient.cancelQueries({ queryKey })
      queryClient.setQueryData<ScreeningRulesRead | null>(
        queryKey,
        (latest) =>
          latest && {
            ...latest,
            target_titles: latest.target_titles.map((entry) =>
              entry.id === path.target_title_id ? { ...entry, frequency: body.frequency } : entry,
            ),
          },
      )
    },
  })
  if (saved === undefined) {
    return <p className="hint">Searched for daily once saved; you can change that then.</p>
  }
  return (
    <FrequencyPicker
      label="Search for this"
      value={saved.frequency}
      onChange={(frequency) =>
        save.mutate({ path: { target_title_id: saved.id }, body: { frequency } })
      }
      saving={save.isPending}
      saved={save.isSuccess}
      failed={
        save.isError ? (refusal(save.error) ?? 'Could not save how often. Try again.') : null
      }
    />
  )
}

function LocationsSection({
  draft,
  saved,
  edit,
}: {
  draft: Draft
  saved: Map<number, AcceptableLocationRead>
  edit: Edit
}) {
  const change = (key: string, update: (entry: LocationDraft) => LocationDraft) =>
    edit((d) => ({
      ...d,
      locations: d.locations.map((entry) => (entry.key === key ? update(entry) : entry)),
    }))

  return (
    <section aria-label="Acceptable Locations">
      <h3>Acceptable Locations</h3>
      <p className="hint">
        The way of working and the place together, such as remote in US, or remote, hybrid or
        on-site in New York City. Each gets up to two search words, written for you when you save;
        you can edit them.
      </p>
      {draft.locations.length === 0 && <p className="missing">No Acceptable Locations yet.</p>}
      {draft.locations.length > 0 && (
        <ul className="rows">
          {draft.locations.map((entry) => (
            <li key={entry.key} aria-label={entry.location || 'New Acceptable Location'}>
              <label>
                Acceptable Location
                <input
                  required
                  placeholder="remote in US"
                  value={entry.location}
                  onChange={(event) =>
                    change(entry.key, (e) => ({ ...e, location: event.target.value }))
                  }
                />
              </label>
              <SearchWords
                entry={entry}
                saved={entry.id === null ? undefined : saved.get(entry.id)}
                setWords={(words) => change(entry.key, (e) => ({ ...e, search_words: words }))}
              />
              <div className="actions">
                <button
                  type="button"
                  onClick={() =>
                    edit((d) => ({
                      ...d,
                      locations: d.locations.filter((e) => e.key !== entry.key),
                    }))
                  }
                >
                  Remove Acceptable Location
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="actions">
        <button
          type="button"
          onClick={() =>
            edit((d) => ({
              ...d,
              locations: [
                ...d.locations,
                { key: newKey(), id: null, location: '', search_words: null },
              ],
            }))
          }
        >
          Add Acceptable Location
        </button>
      </div>
    </section>
  )
}

/** A location's search words: the user's own while they edit them; else the stored ones, or
 * how writing them is going. */
function SearchWords({
  entry,
  saved,
  setWords,
}: {
  entry: LocationDraft
  saved: AcceptableLocationRead | undefined
  setWords: (words: string[] | null) => void
}) {
  const queryClient = useQueryClient()
  const again = useMutation({
    ...writeSearchWordsAgainMutation(),
    onSuccess: (rules) => keepCurrent(queryClient, rules),
  })

  if (entry.search_words !== null) {
    const words = entry.search_words
    return (
      <fieldset className="actions" aria-label="Search words">
        {Array.from({ length: MAX_SEARCH_WORDS }, (_, index) => (
          <label key={index}>
            Search word {index + 1}
            <input
              value={words[index] ?? ''}
              onChange={(event) => {
                const next = Array.from({ length: MAX_SEARCH_WORDS }, (_, i) => words[i] ?? '')
                next[index] = event.target.value
                setWords(next)
              }}
            />
          </label>
        ))}
      </fieldset>
    )
  }

  // Reworded or new: the words stored, if any, are for another location
  if (saved === undefined || saved.location !== entry.location) {
    return <p className="hint">Search words are written when you save.</p>
  }

  const typeThem = (
    <button type="button" onClick={() => setWords(saved.search_words ?? [])}>
      {saved.search_words ? 'Edit search words' : 'Type them yourself'}
    </button>
  )

  if (saved.search_words !== null) {
    return (
      <div className="actions">
        <span>
          Search words: <strong>{saved.search_words.join(' · ') || 'none'}</strong>
        </span>
        {typeThem}
      </div>
    )
  }

  if (writingWords(saved)) return <Working>Writing search words…</Working>

  const failure = saved.search_words_run?.failure
  return (
    <>
      <p role="alert">
        {failure ? `Could not write the search words: ${failure.reason}` : 'No search words yet.'}
      </p>
      <div className="actions">
        <button
          type="button"
          disabled={again.isPending}
          aria-busy={again.isPending}
          onClick={() => again.mutate({ path: { acceptable_location_id: saved.id } })}
        >
          Try again
        </button>
        {typeThem}
      </div>
      {again.isError && (
        <p role="alert">{refusal(again.error) ?? 'Could not try again. Try once more.'}</p>
      )}
    </>
  )
}
