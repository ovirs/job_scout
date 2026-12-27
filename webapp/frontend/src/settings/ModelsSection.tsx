import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { age } from '../age'
import {
  getScreeningOptions,
  hideModelMutation,
  listDefaultsOptions,
  listDefaultsQueryKey,
  listModelPricesOptions,
  listModelPricesQueryKey,
  listModelsOptions,
  listModelsQueryKey,
  listOfferedModelsQueryKey,
  refreshModelsMutation,
  resetModelPriceMutation,
  saveShowSnapshotsMutation,
  unhideModelMutation,
} from '../api/@tanstack/react-query.gen'
import type {
  CallStep,
  DefaultRead,
  ModelPriceRead,
  ModelPricesRead,
  ModelRead,
  ModelsRead,
  Provider,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { PROVIDER_NAMES } from '../ModelChoiceFields'
import { dollars, FIELDS, PRICE_FIELDS, PriceForm, usePriceChanged } from '../ModelPrices'
import { refusal } from '../refusal'
import { STEP_NAMES } from '../steps'
import { Loading } from '../Waiting'
import { Help } from './pieces'
import { type Problem, ProblemNotice } from './problems'
import { useModelsChanged } from './saved'
import { sectionHref } from './sections'

/** Which models the pickers offer, what each charges and which steps run on it, in one table. */
export function ModelsSection({ problems }: { problems: Problem[] }) {
  const queryClient = useQueryClient()
  const modelsChanged = useModelsChanged()
  const models = useQuery(listModelsOptions())
  const prices = useQuery(listModelPricesOptions())
  const defaults = useQuery(listDefaultsOptions())
  const screening = useQuery(getScreeningOptions())
  const refresh = useMutation({
    ...refreshModelsMutation(),
    onSuccess: async (refreshed) => {
      queryClient.setQueryData(listModelsQueryKey(), refreshed)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: listOfferedModelsQueryKey() }),
        // Whether each step's default can be used, and its recommended choice is offered,
        // comes from the listing
        queryClient.invalidateQueries({ queryKey: listDefaultsQueryKey() }),
        queryClient.invalidateQueries({ queryKey: listModelPricesQueryKey() }),
      ])
    },
  })
  const snapshots = useMutation({ ...saveShowSnapshotsMutation(), onSuccess: modelsChanged })

  return (
    <>
      <h3>Models and prices</h3>
      <p className="hint">
        What the stages can choose from, and what each model charges, in dollars per million
        tokens. Automatic work never runs on a model without a price.
      </p>
      {problems
        .filter((each) => each.fix === 'models')
        .map((each) => (
          <ProblemNotice key={each.id} problem={each} at="models" />
        ))}
      {(models.isPending || prices.isPending) && <Loading />}
      {models.isError && <p role="alert">Could not load the models.</p>}
      {prices.isError && <p role="alert">Could not load the model prices.</p>}
      {(defaults.isError || screening.isError) && (
        <p role="alert">Could not load which steps run on each model.</p>
      )}
      {models.data && (
        <>
          <div className="toolbar">
            <button
              type="button"
              onClick={() => refresh.mutate({})}
              disabled={refresh.isPending}
              aria-busy={refresh.isPending}
            >
              {refresh.isPending ? 'Refreshing…' : 'Refresh'}
            </button>
            {models.data.providers.map(
              (each) =>
                each.fetched_at && (
                  <span key={each.provider} className="hint">
                    {each.name} listed {age(each.fetched_at)}
                  </span>
                ),
            )}
            <label className="check">
              <input
                type="checkbox"
                checked={models.data.show_snapshots}
                disabled={snapshots.isPending}
                onChange={(event) =>
                  snapshots.mutate({ body: { show_snapshots: event.target.checked } })
                }
              />
              Show dated snapshots, such as <code>gpt-5-2025-08-07</code>
            </label>
          </div>
          {snapshots.isError && <p role="alert">Could not save that. Try again.</p>}
          {refresh.isError && <p role="alert">Could not refresh the models. Try again.</p>}
          {models.data.providers.map(
            (each) =>
              each.refused && (
                <p key={each.provider} role="alert">
                  {each.refused}
                </p>
              ),
          )}
          {models.data.providers.length === 0 && (
            <p className="missing">Add a Provider's key to list its models.</p>
          )}
        </>
      )}
      {models.data && prices.data && (
        <ModelsTable
          rows={modelRows(
            models.data,
            prices.data,
            defaults.data ?? [],
            screening.data?.model ?? null,
          )}
        />
      )}
      {prices.data && <AboutPrices prices={prices.data} />}
    </>
  )
}

/** A model with what the Provider lists of it, its price and the steps that run on it. */
type ModelRow = {
  provider: Provider
  id: string
  /** Null for a model no key lists: one of another account's, say, or that only screens. */
  listed: ModelRead | null
  price: ModelPriceRead | null
  steps: CallStep[]
}

/** Every model listed for a key or with a price, by Provider: those listed first, in the order
 * the Provider lists them. */
function modelRows(
  models: ModelsRead,
  prices: ModelPricesRead,
  defaults: DefaultRead[],
  screeningModel: string | null,
): ModelRow[] {
  const listed = models.providers.flatMap((each) => each.models)
  const isListed = (price: ModelPriceRead) =>
    listed.some((each) => each.provider === price.provider && each.id === price.model)
  const steps = (provider: Provider, id: string): CallStep[] => [
    ...defaults
      .filter((each) => each.choice?.provider === provider && each.choice.model === id)
      .map((each) => each.step),
    ...(provider === 'google' && id === screeningModel
      ? (['screening', 'board_check'] as const)
      : []),
  ]
  return (Object.keys(PROVIDER_NAMES) as Provider[]).flatMap((provider) => [
    ...listed
      .filter((each) => each.provider === provider)
      .map((each) => ({
        provider,
        id: each.id,
        listed: each,
        price:
          prices.prices.find((p) => p.provider === provider && p.model === each.id) ?? null,
        steps: steps(provider, each.id),
      })),
    ...prices.prices
      .filter((each) => each.provider === provider && !isListed(each))
      .map((each) => ({
        provider,
        id: each.model,
        listed: null,
        price: each,
        steps: steps(provider, each.model),
      })),
  ])
}

/** Which models the table shows. */
const VIEWS = {
  offered: 'Offered or in use',
  unpriced: 'No price',
  all: 'All',
} as const

type View = keyof typeof VIEWS

const SHOWN: Record<View, (row: ModelRow) => boolean> = {
  // One that runs a step shows, offered or not: it may need another, or a price
  offered: (row) => (row.listed !== null && !row.listed.hidden) || row.steps.length > 0,
  unpriced: (row) => !row.price?.price,
  all: () => true,
}

function ModelsTable({ rows }: { rows: ModelRow[] }) {
  const [view, setView] = useState<View>('offered')
  const [find, setFind] = useState('')
  const sought = find.trim().toLowerCase()
  const shown = rows
    .filter(SHOWN[view])
    .filter((row) =>
      `${row.listed?.display_name ?? ''} ${row.id} ${PROVIDER_NAMES[row.provider]}`
        .toLowerCase()
        .includes(sought),
    )

  return (
    <>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label="Which models">
          {(Object.keys(VIEWS) as View[]).map((each) => (
            <button
              key={each}
              type="button"
              aria-pressed={view === each}
              onClick={() => setView(each)}
            >
              {VIEWS[each]} {rows.filter(SHOWN[each]).length}
            </button>
          ))}
        </div>
        <input
          type="search"
          aria-label="Find a model"
          placeholder="Find a model"
          value={find}
          onChange={(event) => setFind(event.target.value)}
        />
      </div>
      {shown.length === 0 ? (
        <p className="hint">No models here.</p>
      ) : (
        <table aria-label="Models and prices">
          <thead>
            <tr>
              <th scope="col">Model</th>
              {FIELDS.map((field) => (
                <th key={field} scope="col">
                  {PRICE_FIELDS[field]}
                </th>
              ))}
              <th scope="col">Runs</th>
              <th scope="col">
                <span className="visually-hidden">Change</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((row) => (
              <ModelTableRow key={`${row.provider}/${row.id}`} row={row} />
            ))}
          </tbody>
        </table>
      )}
    </>
  )
}

function ModelTableRow({ row }: { row: ModelRow }) {
  const [editing, setEditing] = useState(false)
  const { provider, id, listed, steps } = row
  const price = row.price?.price ?? null
  const next = row.price?.next

  return (
    <>
      <tr className={listed && !listed.hidden ? undefined : 'not-offered'}>
        <td>
          <strong>{listed?.display_name ?? id}</strong>{' '}
          <span className="hint">{PROVIDER_NAMES[provider]}</span>
          {row.price?.own && <Badge tone="accent">Your price</Badge>}
          {listed?.snapshot && <Badge>Snapshot</Badge>}
          {listed?.hidden && <Badge tone="warn">Hidden</Badge>}
          {!listed && <Badge>Not listed</Badge>}
          {listed && (
            <div>
              <code>{id}</code>
            </div>
          )}
          {listed && listed.efforts.length > 0 && (
            <div className="hint">Effort: {listed.efforts.join(', ')}</div>
          )}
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
          <td colSpan={FIELDS.length}>
            <span className="badges">
              <Badge tone="warn">No price</Badge>
            </span>
          </td>
        )}
        <td>
          <span className="badges">
            {steps.map((step) => (
              <Badge key={step} tone="accent">
                {STEP_NAMES[step]}
              </Badge>
            ))}
          </span>
        </td>
        <td>
          <div className="actions">
            {!editing && (
              <button
                type="button"
                aria-label={`${price ? 'Change' : 'Add'} the price of ${id}`}
                onClick={() => setEditing(true)}
              >
                {price ? 'Change price' : 'Add price'}
              </button>
            )}
            {listed && <OfferButton model={listed} />}
          </div>
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={FIELDS.length + 3}>
            <PriceEditor
              provider={provider}
              model={id}
              listed={row.price}
              onDone={() => setEditing(false)}
            />
          </td>
        </tr>
      )}
    </>
  )
}

/** Stops offering the model in every picker, or offers it again. */
function OfferButton({ model }: { model: ModelRead }) {
  const modelsChanged = useModelsChanged()
  const hide = useMutation({ ...hideModelMutation(), onSuccess: modelsChanged })
  const unhide = useMutation({ ...unhideModelMutation(), onSuccess: modelsChanged })
  const pending = hide.isPending || unhide.isPending

  return (
    <>
      <button
        type="button"
        aria-label={model.hidden ? `Offer ${model.id} again` : `Hide ${model.id}`}
        onClick={() =>
          (model.hidden ? unhide : hide).mutate({
            path: { provider: model.provider, model_id: model.id },
          })
        }
        disabled={pending}
        aria-busy={pending}
      >
        {model.hidden ? 'Offer again' : 'Hide'}
      </button>
      {(hide.isError || unhide.isError) && <p role="alert">Could not save that. Try again.</p>}
    </>
  )
}

/** The form for the user's own price of the model, and the way back to the shipped one. */
function PriceEditor({
  provider,
  model,
  listed,
  onDone,
}: {
  provider: Provider
  model: string
  listed: ModelPriceRead | null
  onDone: () => void
}) {
  const reset = useMutation({ ...resetModelPriceMutation(), onSuccess: usePriceChanged() })
  return (
    <div className="price-editor">
      <PriceForm
        choice={{ provider, model }}
        price={listed?.price ?? null}
        onSaved={onDone}
        onCancel={onDone}
      />
      {listed?.reset_to && (
        <button
          type="button"
          disabled={reset.isPending}
          aria-busy={reset.isPending}
          onClick={() =>
            reset.mutate({ path: { provider, model_id: model } }, { onSuccess: onDone })
          }
        >
          Drop your price
        </button>
      )}
      {reset.isError && (
        <p role="alert">{refusal(reset.error) ?? 'Could not drop it. Try again.'}</p>
      )}
    </div>
  )
}

/** When and where the shipped prices were checked, and what a price changes. */
function AboutPrices({ prices }: { prices: ModelPricesRead }) {
  return (
    <>
      <p className="hint">
        The prices that ship with the app were checked on {prices.checked_on}, at each Provider's
        standard rate:{' '}
        {prices.sources.map(({ provider, name, url }, index) => (
          <span key={provider}>
            {index > 0 && ', '}
            <a href={url} target="_blank" rel="noreferrer">
              {name}'s price page
            </a>
          </span>
        ))}
        . If you pay another rate, or nothing on a free tier, set your own. The Decisions models
        need none for Google's free tier: their calls count as $0 until{' '}
        <a href={sectionHref('accounts')}>Accounts</a> says that your Google key is on the paid
        one.
      </p>
      <Help label="Which models are listed, and what a price changes">
        <p>
          The models are those your Providers list for your keys, less those for images, video,
          audio, speech, embeddings and moderation. The list is fetched again each day; refresh it
          to see a model released today. Hide any model you do not want offered. One not listed for
          a key cannot be chosen, but its price can be set.
        </p>
        <p>
          Every call is saved with its cost at its model's price when it was made, or $0 for a
          Decisions call on Google's free tier; changing a price later leaves saved costs as they
          are. A model with no price has calls of unknown cost: you can still run it yourself, but
          automatic work on it waits until you add its price, which also works out what its calls
          cost so far.
        </p>
      </Help>
    </>
  )
}
