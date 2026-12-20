import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  addToWatchlistMutation,
  listWatchlistOptions,
  listWatchlistQueryKey,
  removeFromWatchlistMutation,
  renameWatchlistEntryMutation,
} from './api/@tanstack/react-query.gen'
import type { WatchlistEntryRead } from './api/types.gen'
import { age } from './age'
import { Badge } from './Badge'
import { refusal } from './refusal'
import { Loading } from './Waiting'

/** The companies whose boards the Pipelines pull. */
export function WatchlistPage() {
  const entries = useQuery(listWatchlistOptions())

  return (
    <section>
      <h2>Watchlist</h2>
      <p>
        The companies whose Job Postings the Pipelines pull. Paste the URL of a company's careers
        board, or of one of its postings, on a supported ATS to watch it.
      </p>
      <AddToWatchlistForm />
      {entries.isPending && <Loading />}
      {entries.isError && <p role="alert">Could not load the Watchlist.</p>}
      {entries.isSuccess && entries.data.length === 0 && <p>No companies watched yet.</p>}
      {entries.isSuccess && entries.data.length > 0 && (
        <ul className="panel rows" aria-label="Watched companies">
          {entries.data.map((entry) => (
            <WatchlistItem key={entry.id} entry={entry} />
          ))}
        </ul>
      )}
    </section>
  )
}

function useRefreshWatchlist() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: listWatchlistQueryKey() })
}

function AddToWatchlistForm() {
  const refresh = useRefreshWatchlist()
  const [url, setUrl] = useState('')
  const add = useMutation({
    ...addToWatchlistMutation(),
    onSuccess: () => {
      setUrl('')
      refresh()
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    add.mutate({ body: { url: url.trim() } })
  }

  return (
    <form className="panel" onSubmit={submit}>
      <label>
        Board or posting URL
        <input
          required
          type="text"
          inputMode="url"
          placeholder="https://job-boards.greenhouse.io/acme"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
        />
      </label>
      <button type="submit" disabled={add.isPending || url.trim() === ''} aria-busy={add.isPending}>
        {add.isPending ? 'Adding…' : 'Watch'}
      </button>
      {add.isError && (
        <p role="alert">{refusal(add.error) ?? 'Could not add the company. Try again.'}</p>
      )}
    </form>
  )
}

function WatchlistItem({ entry }: { entry: WatchlistEntryRead }) {
  const refresh = useRefreshWatchlist()
  const [editedName, setEditedName] = useState<string | null>(null)
  const rename = useMutation({
    ...renameWatchlistEntryMutation(),
    onSuccess: () => {
      setEditedName(null)
      refresh()
    },
  })
  const remove = useMutation({ ...removeFromWatchlistMutation(), onSuccess: refresh })
  const path = { entry_id: entry.id }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (editedName !== null) rename.mutate({ path, body: { company_name: editedName } })
  }

  function confirmRemove() {
    const question = `Stop watching ${entry.company_name}? Its stored Job Postings are kept.`
    if (window.confirm(question)) remove.mutate({ path })
  }

  if (editedName !== null) {
    return (
      <li aria-label={entry.company_name}>
        <form onSubmit={submit}>
          <input
            aria-label="Company name"
            required
            value={editedName}
            onChange={(event) => setEditedName(event.target.value)}
          />
          <div className="actions">
            <button
              type="submit"
              disabled={
                rename.isPending ||
                editedName.trim() === '' ||
                editedName.trim() === entry.company_name
              }
              aria-busy={rename.isPending}
            >
              {rename.isPending ? 'Saving…' : 'Save'}
            </button>
            <button type="button" onClick={() => setEditedName(null)}>
              Cancel
            </button>
          </div>
          {rename.isError && <p role="alert">Could not rename. Try again.</p>}
        </form>
      </li>
    )
  }

  return (
    <li aria-label={entry.company_name}>
      <strong>{entry.company_name}</strong>{' '}
      <span className="badges">
        <Badge>{entry.ats_label}</Badge>
        {entry.status === 'broken' && <Badge tone="bad">Broken</Badge>}
        {entry.status === 'rejected_by_discovery' && <Badge tone="warn">Rejected by discovery</Badge>}
        {entry.status === 'active' && !entry.verified && <Badge tone="warn">Not pulled yet</Badge>}
      </span>
      <div className="hint">
        {entry.ats_board} · {entry.origin === 'manual' ? 'added by you' : 'found by discovery'}
        {entry.discovered_by &&
          ` (${entry.discovered_by.target_title} · ${entry.discovered_by.location_word})`}{' '}
        {age(entry.discovered_at ?? entry.added_at)}
      </div>
      <div className="actions">
        <button type="button" onClick={() => setEditedName(entry.company_name)}>
          Rename
        </button>
        <button
          type="button"
          onClick={confirmRemove}
          disabled={remove.isPending}
          aria-busy={remove.isPending}
        >
          Remove
        </button>
      </div>
      {remove.isError && <p role="alert">Could not remove. Try again.</p>}
    </li>
  )
}
