import { useMutation } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { refusal } from '../refusal'

/** Saves a key with `saveKey`, which resolves once the company it is for accepts the key; shows
 * the reason if it does not. */
export function KeyForm({
  name,
  saveKey,
  onSaved,
  onCancel,
}: {
  name: string
  saveKey: (apiKey: string) => Promise<unknown>
  onSaved?: () => void
  onCancel?: () => void
}) {
  const [apiKey, setApiKey] = useState('')
  const save = useMutation({
    mutationFn: saveKey,
    onSuccess: () => {
      setApiKey('')
      onSaved?.()
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    save.mutate(apiKey)
  }

  return (
    <form onSubmit={submit}>
      <label>
        {name} API key
        <input
          type="password"
          autoComplete="off"
          required
          value={apiKey}
          onChange={(event) => setApiKey(event.target.value)}
        />
      </label>
      <div className="actions">
        <button
          type="submit"
          disabled={save.isPending || apiKey.trim() === ''}
          aria-busy={save.isPending}
        >
          {save.isPending ? 'Checking…' : 'Save key'}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} disabled={save.isPending}>
            Cancel
          </button>
        )}
      </div>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not save the key. Try again.'}</p>
      )}
    </form>
  )
}
