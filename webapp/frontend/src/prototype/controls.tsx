// PROTOTYPE (#256), throwaway. The leaf controls the variants share; each has its own layout.
import { useMutation } from '@tanstack/react-query'
import { type FormEvent, useEffect, useState } from 'react'
import { addToWatchlistMutation } from '../api/@tanstack/react-query.gen'
import { age } from '../age'
import { Badge } from '../Badge'
import { refusal } from '../refusal'
import { DEFINITIONS, type Entry, setParams, useEntryActions, useParam, useRefresh } from './store'

/** Searches as the user types, a moment after they stop. */
export function SearchBox({ onSearch }: { onSearch?: () => void }) {
  const q = useParam('q') ?? ''
  const [typed, setTyped] = useState(q)
  useEffect(() => {
    if (typed === q) return
    const timer = setTimeout(() => {
      setParams({ q: typed.trim() === '' ? null : typed, page: null })
      onSearch?.()
    }, 250)
    return () => clearTimeout(timer)
  }, [typed, q, onSearch])
  return (
    <input
      className="w-search"
      type="search"
      aria-label="Search companies"
      placeholder="Search by company or board name"
      value={typed}
      onChange={(event) => setTyped(event.target.value)}
    />
  )
}

/** Watching a company by URL: a button that opens the form, since it is used far less than
 * the list is read. */
export function WatchCompany() {
  const refresh = useRefresh()
  const [url, setUrl] = useState<string | null>(null)
  const [added, setAdded] = useState<string | null>(null)
  const add = useMutation({
    ...addToWatchlistMutation(),
    onSuccess: (entry) => {
      setAdded(entry.company_name)
      setUrl(null)
      refresh()
    },
  })
  if (url === null) {
    return (
      <span className="w-inline">
        <button type="button" onClick={() => setUrl('')}>
          + Watch a company
        </button>
        {added && (
          <button type="button" className="w-quiet" onClick={() => setParams({ q: added, page: null })}>
            {added} added. Show it
          </button>
        )}
      </span>
    )
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (url) add.mutate({ body: { url: url.trim() } })
  }
  return (
    <form className="w-watch" onSubmit={submit}>
      <input
        autoFocus
        required
        aria-label="Board or posting URL"
        inputMode="url"
        placeholder="Board or posting URL, e.g. https://job-boards.greenhouse.io/acme"
        value={url}
        onChange={(event) => setUrl(event.target.value)}
      />
      <button type="submit" disabled={add.isPending || url.trim() === ''} aria-busy={add.isPending}>
        Watch
      </button>
      <button type="button" onClick={() => setUrl(null)}>
        Cancel
      </button>
      {add.isError && <p role="alert">{refusal(add.error) ?? 'Could not add the company. Try again.'}</p>}
    </form>
  )
}

export function Definitions() {
  return (
    <details className="w-definitions">
      <summary>What the numbers mean</summary>
      <dl className="facts">
        {DEFINITIONS.map(({ label, text }) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{text}</dd>
          </div>
        ))}
      </dl>
    </details>
  )
}

/** Only what is out of the ordinary: a company pulled without trouble gets no badge. */
export function StateBadges({ entry }: { entry: Entry }) {
  return (
    <>
      {entry.status === 'broken' && <Badge tone="bad">Broken</Badge>}
      {entry.status === 'active' && entry.last_pull_status === 'failed' && (
        <Badge tone="bad">Last pull failed</Badge>
      )}
      {entry.status === 'active' && entry.last_pull_status === 'rate_limited' && (
        <Badge tone="warn">Rate limited</Badge>
      )}
      {entry.status === 'active' && entry.last_pull_status === 'unchecked' && (
        <Badge tone="warn">Board not checked yet</Badge>
      )}
      {entry.status === 'active' && entry.last_pull_at === null && <Badge tone="warn">Not pulled yet</Badge>}
    </>
  )
}

/** Where it came from, and what went wrong, in sentences. */
export function About({ entry }: { entry: Entry }) {
  return (
    <>
      <p className="hint">
        {entry.ats_label} board <strong>{entry.ats_board}</strong>,{' '}
        {entry.origin === 'manual' ? 'added by you' : 'found by discovery'}
        {entry.discovered_by &&
          ` (${entry.discovered_by.target_title} · ${entry.discovered_by.location_word})`}{' '}
        {age(entry.discovered_at ?? entry.added_at)}
        {entry.last_pull_at !== null && `, last pulled ${age(entry.last_pull_at)}`}.
      </p>
      {entry.status === 'rejected_by_discovery' && <p>{entry.board_decision?.reason}</p>}
      {entry.last_pull_error !== null && <p className="w-error">{entry.last_pull_error}</p>}
      {entry.status === 'broken' && (
        <p>
          Its pull failed 7 times in a row, so it is no longer pulled and its open Job Postings were
          closed. Paste its URL again to give it another try.
        </p>
      )}
    </>
  )
}

/** Rename and remove, or add anyway for a rejected company: the app's own calls. */
export function EntryActions({ entry, onGone }: { entry: Entry; onGone?: () => void }) {
  const { rename, remove, addAnyway } = useEntryActions(onGone)
  const [name, setName] = useState<string | null>(null)
  const path = { entry_id: entry.id }

  if (entry.status === 'rejected_by_discovery') {
    return (
      <div className="actions">
        <button
          type="button"
          onClick={() => addAnyway.mutate({ path })}
          disabled={addAnyway.isPending}
          aria-busy={addAnyway.isPending}
        >
          Add anyway
        </button>
        {addAnyway.isError && <p role="alert">{refusal(addAnyway.error) ?? 'Could not add the company. Try again.'}</p>}
      </div>
    )
  }
  if (name !== null) {
    return (
      <form
        className="w-inline"
        onSubmit={(event) => {
          event.preventDefault()
          rename.mutate({ path, body: { company_name: name } }, { onSuccess: () => setName(null) })
        }}
      >
        <input
          autoFocus
          required
          aria-label="Company name"
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
        <button
          type="submit"
          disabled={rename.isPending || name.trim() === '' || name.trim() === entry.company_name}
          aria-busy={rename.isPending}
        >
          Save
        </button>
        <button type="button" onClick={() => setName(null)}>
          Cancel
        </button>
        {rename.isError && <p role="alert">Could not rename. Try again.</p>}
      </form>
    )
  }
  return (
    <div className="actions">
      <button type="button" onClick={() => setName(entry.company_name)}>
        Rename
      </button>
      <button
        type="button"
        disabled={remove.isPending}
        aria-busy={remove.isPending}
        onClick={() => {
          if (window.confirm(`Stop watching ${entry.company_name}? Its stored Job Postings are kept.`))
            remove.mutate({ path })
        }}
      >
        Remove
      </button>
      {remove.isError && <p role="alert">Could not remove. Try again.</p>}
    </div>
  )
}

export const count = (n: number) => n.toLocaleString()
export const companies = (n: number) => `${count(n)} ${n === 1 ? 'company' : 'companies'}`
