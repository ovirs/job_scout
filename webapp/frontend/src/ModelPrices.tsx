import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  listModelPricesOptions,
  resetModelPriceMutation,
  saveModelPriceMutation,
} from './api/@tanstack/react-query.gen'
import type {
  FirstRunBudgetRead,
  ModelChoiceBody,
  ModelPriceRead,
  PriceRead,
  SpentRead,
} from './api/types.gen'
import { Badge } from './Badge'
import { refusal } from './refusal'
import { Loading } from './Waiting'

/** What a model charges for, in the order its price is shown and asked for. */
const PRICE_FIELDS = {
  input: 'Input',
  cache_read: 'Cache read',
  cache_write: 'Cache write',
  output: 'Output',
} satisfies Record<keyof PriceRead, string>

const FIELDS = Object.keys(PRICE_FIELDS) as (keyof PriceRead)[]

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
function usePriceChanged() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries()
}

/** What each model charges, by Provider, to change or add. */
export function ModelPricesSection() {
  const prices = useQuery(listModelPricesOptions())

  return (
    <>
      <h3>Model prices</h3>
      <p>
        What each model charges, in dollars per million tokens. Every call is saved with its cost
        at its model's price when it was made; changing a price later leaves saved costs as they
        are. A model with no price has calls of unknown cost: you can still run it yourself, but
        automatic work on it waits until you add its price, which also works out what its calls
        cost so far.
      </p>
      {prices.isPending && <Loading />}
      {prices.isError && <p role="alert">Could not load the model prices.</p>}
      {prices.data && (
        <>
          <p className="hint">
            The prices that ship with the app were checked on {prices.data.checked_on}, at each
            Provider's standard rate. If you pay another rate, or nothing on a free tier, set your
            own.
          </p>
          {prices.data.sources.map(({ provider, name, url }) => {
            const models = prices.data.prices.filter((each) => each.provider === provider)
            const missing = models.filter((each) => each.price === null).length
            return (
              <details key={provider}>
                <summary>
                  {name}: {models.length} models
                  {missing > 0 && `, ${missing} with no price`}
                </summary>
                <p>
                  <a href={url} target="_blank" rel="noreferrer">
                    {name}'s price page
                  </a>
                </p>
                <table aria-label={`${name} model prices`}>
                  <thead>
                    <tr>
                      <th>Model</th>
                      {FIELDS.map((field) => (
                        <th key={field}>{PRICE_FIELDS[field]}</th>
                      ))}
                      <th>
                        <span className="visually-hidden">Change</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {models.map((each) => (
                      <PriceRow key={each.model} listed={each} />
                    ))}
                  </tbody>
                </table>
              </details>
            )
          })}
        </>
      )}
    </>
  )
}

function PriceRow({ listed }: { listed: ModelPriceRead }) {
  const [editing, setEditing] = useState(false)
  const reset = useMutation({ ...resetModelPriceMutation(), onSuccess: usePriceChanged() })
  const { provider, model, price, next } = listed
  const columns = FIELDS.length + 2

  return (
    <>
      <tr>
        <td>
          <code>{model}</code> {listed.own && <Badge tone="accent">Yours</Badge>}
          {next && (
            <div className="hint">
              From {new Date(next.starts_at).toLocaleDateString([], { timeZone: 'UTC' })}:{' '}
              {FIELDS.map(
                (field) => `${PRICE_FIELDS[field].toLowerCase()} ${dollars(next.price[field], 6)}`,
              ).join(', ')}
            </div>
          )}
        </td>
        {price ? (
          FIELDS.map((field) => <td key={field}>{dollars(price[field], 6)}</td>)
        ) : (
          <td colSpan={FIELDS.length} className="missing">
            No price
          </td>
        )}
        <td>
          {!editing && (
            <button
              type="button"
              aria-label={`${price ? 'Change' : 'Add'} the price of ${model}`}
              onClick={() => setEditing(true)}
            >
              {price ? 'Change' : 'Add price'}
            </button>
          )}
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={columns}>
            <PriceForm
              choice={listed}
              price={price}
              onSaved={() => setEditing(false)}
              onCancel={() => setEditing(false)}
            />
            {listed.reset_to && (
              <button
                type="button"
                disabled={reset.isPending}
                aria-busy={reset.isPending}
                onClick={() =>
                  reset.mutate(
                    { path: { provider, model_id: model } },
                    { onSuccess: () => setEditing(false) },
                  )
                }
              >
                Drop your price
              </button>
            )}
            {reset.isError && (
              <p role="alert">{refusal(reset.error) ?? 'Could not drop it. Try again.'}</p>
            )}
          </td>
        </tr>
      )}
    </>
  )
}

/** A model's price to save: all four parts, so that no call's cost leaves tokens out. */
function PriceForm({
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
