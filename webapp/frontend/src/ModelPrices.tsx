import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  listModelPricesOptions,
  saveModelPriceMutation,
} from './api/@tanstack/react-query.gen'
import type {
  FirstRunBudgetRead,
  ModelChoiceBody,
  PriceRead,
  SpentRead,
} from './api/types.gen'
import { refusal } from './refusal'

/** What a model charges for, in the order its price is shown and asked for. */
export const PRICE_FIELDS = {
  input: 'Input',
  cache_read: 'Cache read',
  cache_write: 'Cache write',
  output: 'Output',
} satisfies Record<keyof PriceRead, string>

export const FIELDS = Object.keys(PRICE_FIELDS) as (keyof PriceRead)[]

/** Dollars, down to `digits` after the point where they are not zeros. */
export function dollars(value: number, digits: number): string {
  return value.toLocaleString([], {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: digits,
  })
}

/** What a number of calls cost: "unknown" for calls of a model that had no price, which is not
 * the same as nothing. */
export function costText({
  cost,
  unknown_cost_calls: unknown,
}: Pick<SpentRead, 'cost' | 'unknown_cost_calls'>): string {
  if (cost === null) return 'unknown'
  const known = cost > 0 && cost < 0.0001 ? '<$0.0001' : dollars(cost, 4)
  return unknown === 0 ? known : `${known} + ${unknown} unknown`
}

/** How many calls those were, such as "2 calls". */
export function callCount({ calls }: Pick<SpentRead, 'calls'>): string {
  return calls === 1 ? '1 call' : `${calls.toLocaleString()} calls`
}

/** What First Runs spent of the First Run Budget, such as "$12.50 of $75.00". */
export function spentOfBudget({ budget, spent }: FirstRunBudgetRead): string {
  return budget === null
    ? `${costText(spent)}, with the budget off`
    : `${costText(spent)} of ${dollars(budget, 2)}`
}

/** A price saved or reset can fill in costs, make a default usable and resume waiting work, so
 * everything on screen is asked for again. */
export function usePriceChanged() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries()
}

/** A model's price to save: all four parts, so that no call's cost leaves tokens out. */
export function PriceForm({
  choice,
  price,
  onSaved,
  onCancel,
}: {
  choice: Pick<ModelChoiceBody, 'provider' | 'model'>
  price: PriceRead | null
  onSaved?: () => void
  onCancel?: () => void
}) {
  const priceChanged = usePriceChanged()
  const [typed, setTyped] = useState<Record<keyof PriceRead, string>>({
    input: String(price?.input ?? ''),
    cache_read: String(price?.cache_read ?? ''),
    cache_write: String(price?.cache_write ?? ''),
    output: String(price?.output ?? ''),
  })
  const save = useMutation({
    ...saveModelPriceMutation(),
    onSuccess: async () => {
      await priceChanged()
      onSaved?.()
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    save.mutate({ path: { provider: choice.provider, model_id: choice.model }, body: typed })
  }

  return (
    <form onSubmit={submit} aria-label={`Price of ${choice.model}`}>
      <p className="hint">
        Dollars per million tokens. Where the Provider lists no cache price, give its input price.
      </p>
      <div className="toolbar">
        {FIELDS.map((field) => (
          <label key={field}>
            {PRICE_FIELDS[field]}
            <input
              type="number"
              min={0}
              step="any"
              required
              value={typed[field]}
              onChange={(event) => {
                setTyped({ ...typed, [field]: event.target.value })
                save.reset()
              }}
            />
          </label>
        ))}
      </div>
      <div className="actions">
        <button type="submit" disabled={save.isPending} aria-busy={save.isPending}>
          Save price
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} disabled={save.isPending}>
            Cancel
          </button>
        )}
      </div>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not save the price. Try again.'}</p>
      )}
    </form>
  )
}

/** Before a model is chosen for steps that run automatically: asks for its price if it has
 * none. Nothing for a model with a price. */
export function MissingPrice({ choice }: { choice: ModelChoiceBody }) {
  const prices = useQuery(listModelPricesOptions())
  const listed = prices.data?.prices.find(
    (each) => each.provider === choice.provider && each.model === choice.model,
  )
  if (!listed || listed.price) return null
  return (
    <section className="panel" aria-label="Missing price">
      <p>
        <strong>{choice.model} has no price.</strong> Some steps run automatically, which never
        call a model whose cost is unknown. Add its price to use it, or choose another model.
      </p>
      <PriceForm key={`${choice.provider}/${choice.model}`} choice={choice} price={null} />
    </section>
  )
}
