import type { UseMutationResult } from '@tanstack/react-query'
import { type FormEvent, type ReactNode, useState } from 'react'
import { refusal } from '../refusal'

/** The highest limit in dollars the API takes. */
const MAX_DOLLARS = 1_000_000

/** A limit in dollars, or none, saved with its button. `children` say what is used of it. */
export function DollarLimitForm(props: {
  name: string
  amountLabel: string
  noun: 'cap' | 'budget'
  saved: number | null
  save: Pick<
    UseMutationResult<unknown, unknown, never>,
    'isPending' | 'isSuccess' | 'isError' | 'error' | 'reset'
  >
  onSave: (amount: number | null) => void
  children: ReactNode
}) {
  const { name, noun, saved, save } = props
  const [limited, setLimited] = useState(saved !== null)
  const [amount, setAmount] = useState(String(saved ?? ''))
  const dollarsGiven = Number(amount)
  const valid =
    !limited || (amount.trim() !== '' && dollarsGiven >= 0.01 && dollarsGiven <= MAX_DOLLARS)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) props.onSave(limited ? dollarsGiven : null)
  }

  return (
    <form onSubmit={submit} aria-label={name}>
      {props.children}
      <label className="check">
        <input
          type="checkbox"
          checked={limited}
          onChange={(event) => {
            setLimited(event.target.checked)
            save.reset()
          }}
        />
        {name}
      </label>
      <label>
        {props.amountLabel}
        <input
          type="number"
          min={0.01}
          max={MAX_DOLLARS}
          step={0.01}
          required={limited}
          disabled={!limited}
          value={amount}
          onChange={(event) => {
            setAmount(event.target.value)
            save.reset()
          }}
        />
      </label>
      <div className="actions">
        <button type="submit" disabled={!valid || save.isPending} aria-busy={save.isPending}>
          Save {noun}
        </button>
        {save.isSuccess && <span className="hint">Saved</span>}
      </div>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? `Could not save the ${noun}. Try again.`}</p>
      )}
    </form>
  )
}
