import { useMutation } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { addToWatchlistMutation } from '../api/@tanstack/react-query.gen'
import type { WatchlistEntryRead } from '../api/types.gen'
import { refusal } from '../refusal'
import { useRefresh } from './useRefresh'

/** Watching a company by its URL: a button that opens the form, since it is used far less than
 * the list is read. */
export function WatchCompany({ onShow }: { onShow: (added: WatchlistEntryRead) => void }) {
  const refresh = useRefresh()
  const [url, setUrl] = useState<string | null>(null)
  const [added, setAdded] = useState<WatchlistEntryRead | null>(null)
  const add = useMutation({
    ...addToWatchlistMutation(),
    onSuccess: (entry) => {
      setAdded(entry)
      setUrl(null)
      return refresh()
    },
  })

  if (url === null) {
    return (
      <div className="actions">
        <button
          type="button"
          onClick={() => {
            add.reset()
            setUrl('')
          }}
        >
          + Watch a company
        </button>
        {added && (
          <span role="status">
            {added.company_name} added.{' '}
            <button
              type="button"
              onClick={() => {
                setAdded(null)
                onShow(added)
              }}
            >
              Show it
            </button>
          </span>
        )}
      </div>
    )
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (url) add.mutate({ body: { url: url.trim() } })
  }
  return (
    <form className="watch-company" onSubmit={submit}>
      <label>
        Board or posting URL
        <input
          autoFocus
          required
          type="text"
          inputMode="url"
          placeholder="https://job-boards.greenhouse.io/acme"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
        />
      </label>
      <div className="actions">
        <button type="submit" disabled={add.isPending || url.trim() === ''} aria-busy={add.isPending}>
          {add.isPending ? 'Adding…' : 'Watch'}
        </button>
        <button type="button" onClick={() => setUrl(null)}>
          Cancel
        </button>
      </div>
      <p className="hint">
        Paste the URL of a company's careers board, or of one of its postings, on a supported ATS.
      </p>
      {add.isError && (
        <p role="alert">{refusal(add.error) ?? 'Could not add the company. Try again.'}</p>
      )}
    </form>
  )
}
