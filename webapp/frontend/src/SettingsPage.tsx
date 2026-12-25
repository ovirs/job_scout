import {
  type UseMutationResult,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import { type FormEvent, type ReactNode, useState } from 'react'
import { age } from './age'
import {
  getDiscoveryOptionsOptions,
  getDiscoveryOptionsQueryKey,
  getFirstRunBudgetOptions,
  getLlmUsageOptions,
  getScreeningOptions,
  getScreeningQueryKey,
  getSetupQueryKey,
  listWaitsQueryKey,
  hideModelMutation,
  listAtsFrequenciesOptions,
  listAtsFrequenciesQueryKey,
  listDefaultsOptions,
  listDefaultsQueryKey,
  listModelPricesQueryKey,
  listModelsOptions,
  listModelsQueryKey,
  listOfferedModelsOptions,
  listOfferedModelsQueryKey,
  listProvidersOptions,
  listProvidersQueryKey,
  listSearchProvidersOptions,
  listSearchProvidersQueryKey,
  listSearchRequestsOptions,
  listSearchRequestsQueryKey,
  refreshModelsMutation,
  removeProviderKeyMutation,
  removeSearchProviderKeyMutation,
  saveAtsFrequencyMutation,
  saveDefaultsMutation,
  saveDiscoveryOptionsMutation,
  saveFirstRunBudgetMutation,
  saveProviderKeyMutation,
  saveProviderMonthlyCapMutation,
  saveSearchProviderFrequencyMutation,
  saveSearchProviderKeyMutation,
  saveSearchProviderMonthlyCapMutation,
  saveSearchProviderPagesMutation,
  saveSerperFreshnessMutation,
  saveSerperFullSweepMutation,
  saveShowSnapshotsMutation,
  unhideModelMutation,
} from './api/@tanstack/react-query.gen'
import { estimateSearchRequests } from './api/sdk.gen'
import type {
  AtsFrequencyRead,
  DefaultRead,
  DefaultsSave,
  EstimateDraft,
  Freshness,
  FullSweepFrequency,
  ModelChoiceBody,
  ModelRead,
  OfferedModelRead,
  Provider,
  ProviderKeyRead,
  ProviderModelsRead,
  ProviderRead,
  SearchProviderRead,
  SearchRequestsRead,
  TokensUsedRead,
} from './api/types.gen'
import { Badge } from './Badge'
import { CapNotices, day } from './CapNotices'
import { DiscoveryDraftProvider, hasChanges, useDiscoveryDraft } from './DiscoveryDraft'
import { DraftPicker, FREQUENCY_NAMES } from './FrequencyPicker'
import {
  ModelChoiceFields,
  PROVIDER_NAMES,
  offeredModel,
  sameChoice,
  validChoice,
} from './ModelChoiceFields'
import {
  MissingPrice,
  ModelPricesSection,
  callCount,
  costText,
  dollars,
  spentOfBudget,
} from './ModelPrices'
import { refusal } from './refusal'
import { ScreeningTuning } from './ScreeningTuning'
import { STEP_NAMES } from './steps'
import { Loading } from './Waiting'

/** The Settings page: how the app is set up to run. */
export function SettingsPage() {
  return (
    <section>
      <h2>Settings</h2>
      <ProvidersSection />
      <FirstRunBudgetSection />
      <ModelsSection />
      <DefaultsSection />
      <ModelPricesSection />
      <DiscoveryDraftProvider>
        <SearchProvidersSection />
        <DiscoverySection />
      </DiscoveryDraftProvider>
      <ScreeningSection />
      <UsageSection />
    </section>
  )
}

/** Every change to a key can set the app up, or undo it, so the setup gate asks again; a
 * saved key also lists its Provider's models, and a removed one takes them away. */
function useKeyChanged() {
  const queryClient = useQueryClient()
  const modelsChanged = useModelsChanged()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listProvidersQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getSetupQueryKey() }),
      // Saving a key tries a Provider that refused calls at once
      queryClient.invalidateQueries({ queryKey: listWaitsQueryKey() }),
      // A Google key lets Screening run
      queryClient.invalidateQueries({ queryKey: getScreeningQueryKey() }),
      modelsChanged(),
    ])
}

/** Every change to the models offered shows in Settings and in every picker, and can make a
 * step's default usable or not. */
function useModelsChanged() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listModelsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: listOfferedModelsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: listDefaultsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: listModelPricesQueryKey() }),
    ])
}

/** Saving defaults shows in Settings, and can finish setting the app up. */
function useDefaultsChanged() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listDefaultsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getSetupQueryKey() }),
    ])
}

function ProvidersSection() {
  const providers = useQuery(listProvidersOptions())

  return (
    <>
      <h3>Providers</h3>
      <p>
        The companies whose models the app calls, with your API key for each. You need only one.
        A key is checked with the Provider before it is saved, and is never shown in full again.
      </p>
      <p className="hint">
        Each Provider has a Monthly Cap in dollars, $25 unless you choose otherwise or turn it off.
        Once its calls in a calendar month (UTC) have cost that much, automatic work on it waits
        until the next month, or until you raise the cap; calls under way finish, so the month may
        end slightly past it. Work you start yourself always runs, and counts. First Runs do not
        count, and go on: they draw on the First Run Budget below.
      </p>
      {providers.isPending && <Loading />}
      {providers.isError && <p role="alert">Could not load the Providers.</p>}
      {providers.data && (
        <ul className="rows" aria-label="Providers">
          {providers.data.map((provider) => (
            <ProviderItem key={provider.provider} provider={provider} />
          ))}
        </ul>
      )}
    </>
  )
}

function ProviderItem({ provider }: { provider: ProviderRead }) {
  const keyChanged = useKeyChanged()
  const save = useMutation({ ...saveProviderKeyMutation(), onSuccess: keyChanged })
  const remove = useMutation({ ...removeProviderKeyMutation(), onSuccess: keyChanged })
  const path = { provider: provider.provider }

  if (!provider.available) {
    return (
      <li>
        <strong>{provider.name}</strong> <Badge>Not available yet</Badge>
      </li>
    )
  }

  return (
    <KeyItem
      name={provider.name}
      storedKey={provider.key}
      saveKey={(api_key) => save.mutateAsync({ path, body: { api_key } })}
      removeKey={() => remove.mutateAsync({ path })}
      removing="If it is your only Provider, the app returns to the setup screen."
      note={
        <>
          {provider.provider === 'google' && <GoogleScreeningNote />}
          <ProviderCapForm provider={provider} />
        </>
      }
    />
  )
}

/** What a Provider's calls cost this month toward its Monthly Cap, and when the work a cap
 * reached holds resumes. */
function CostThisMonth({ provider }: { provider: ProviderRead }) {
  const { monthly_cap: cap, toward_cap: spent, cap_resumes_on: resumesOn } = provider
  return (
    <>
      <div className="hint">
        This month: {costText(spent)}
        {cap === null ? ', with no Monthly Cap' : ` of its Monthly Cap of ${dollars(cap, 2)}`}, for{' '}
        {callCount(spent)}, First Runs left out.
        {spent.unknown_cost_calls > 0 &&
          ' A call whose cost is unknown counts once its model has a price.'}
      </div>
      {resumesOn && (
        <p role="alert">
          {provider.name} reached its Monthly Cap: automatic work on it waits, and resumes on{' '}
          {day(resumesOn)} (UTC), or once you raise or turn off its cap.
        </p>
      )}
    </>
  )
}

/** A Provider's Monthly Cap in dollars, or none, saved with its button, with what it cost this
 * month. */
function ProviderCapForm({ provider }: { provider: ProviderRead }) {
  const queryClient = useQueryClient()
  const save = useMutation({
    ...saveProviderMonthlyCapMutation(),
    // The work an earlier cap held may resume, on any page
    onSuccess: () => queryClient.invalidateQueries(),
  })
  return (
    <DollarLimitForm
      name={`Monthly Cap on ${provider.name}`}
      amountLabel="Dollars a month"
      noun="cap"
      saved={provider.monthly_cap}
      save={save}
      onSave={(monthly_cap) =>
        save.mutate({ path: { provider: provider.provider }, body: { monthly_cap } })
      }
    >
      <CostThisMonth provider={provider} />
    </DollarLimitForm>
  )
}

/** The one amount all First Runs may cost, and what they spent of it. */
function FirstRunBudgetSection() {
  const queryClient = useQueryClient()
  const budget = useQuery(getFirstRunBudgetOptions())
  const save = useMutation({
    ...saveFirstRunBudgetMutation(),
    // The work an earlier budget held may resume, on any page
    onSuccess: () => queryClient.invalidateQueries(),
  })

  return (
    <>
      <h3>First Run Budget</h3>
      <p className="hint">
        One amount in dollars for all First Runs, $75 unless you choose otherwise or turn it off:
        what the app spends by itself, on every Provider, on the postings that the first search of
        each ATS brings in. It draws on this budget and not on the Monthly Caps. Once the budget is
        spent, that work waits until you raise it: no new month renews it. Calls under way finish,
        so it may end slightly past it. Work you start yourself always runs, and counts toward the
        Monthly Caps.
      </p>
      {budget.isPending && <Loading />}
      {budget.isError && <p role="alert">Could not load the First Run Budget.</p>}
      {budget.data && (
        <DollarLimitForm
          name="First Run Budget"
          amountLabel="Dollars for all First Runs"
          noun="budget"
          saved={budget.data.budget}
          save={save}
          onSave={(amount) => save.mutate({ body: { budget: amount } })}
        >
          <div className="hint">
            Spent: {spentOfBudget(budget.data)}, for {callCount(budget.data.spent)}.
            {budget.data.spent.unknown_cost_calls > 0 &&
              ' A call whose cost is unknown counts once its model has a price.'}
          </div>
          {budget.data.reached && (
            <p role="alert">
              First Runs used up the First Run Budget: their work waits until you raise it or turn
              it off.
            </p>
          )}
        </DollarLimitForm>
      )}
    </>
  )
}

/** The highest limit in dollars the API takes. */
const MAX_DOLLARS = 1_000_000

/** A limit in dollars, or none, saved with its button. `children` say what is used of it. */
function DollarLimitForm(props: {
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

/** What Screening sends Google, beside the Google key's form. */
function GoogleScreeningNote() {
  return (
    <p className="hint">
      Screening runs on this key: it sends Google each pulled posting and your Screening Rules,
      never your Career Profile, Preferences, Deal Breakers or Writing Guide. On Google's free
      tier, Google may use what is sent to improve its products, and people may review it. See
      Screening in the README.
    </p>
  )
}

/** A company the app calls with a key of the user's: the key, masked, to replace or remove, or
 * the form to add one. `removing` warns what removing the key does. */
function KeyItem({
  name,
  storedKey,
  saveKey,
  removeKey,
  removing,
  note,
}: {
  name: string
  storedKey: ProviderKeyRead | null
  saveKey: (apiKey: string) => Promise<unknown>
  removeKey: () => Promise<unknown>
  removing: string
  note?: ReactNode
}) {
  const [replacing, setReplacing] = useState(false)
  const remove = useMutation({ mutationFn: removeKey })

  function confirmRemove() {
    if (window.confirm(`Remove your ${name} key?\n\n${removing}`)) remove.mutate()
  }

  return (
    <li aria-label={name}>
      <strong>{name}</strong>{' '}
      {storedKey ? (
        <>
          <code>{storedKey.masked}</code>, saved {age(storedKey.saved_at)}
        </>
      ) : (
        <span className="missing">No key</span>
      )}
      {note}
      {storedKey && !replacing && (
        <div className="actions">
          <button type="button" onClick={() => setReplacing(true)}>
            Replace key
          </button>
          <button
            type="button"
            onClick={confirmRemove}
            disabled={remove.isPending}
            aria-busy={remove.isPending}
          >
            Remove key
          </button>
        </div>
      )}
      {(!storedKey || replacing) && (
        <KeyForm
          name={name}
          saveKey={saveKey}
          onSaved={() => setReplacing(false)}
          onCancel={storedKey ? () => setReplacing(false) : undefined}
        />
      )}
      {remove.isError && <p role="alert">Could not remove the key. Try again.</p>}
    </li>
  )
}

function ModelsSection() {
  const queryClient = useQueryClient()
  const modelsChanged = useModelsChanged()
  const models = useQuery(listModelsOptions())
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
      <h3>Models</h3>
      <p>
        The models your Providers list for your keys, less those for images, video, audio,
        speech, embeddings and moderation. The list is fetched again each day; refresh it to see
        a model released today. Hide any model you do not want offered.
      </p>
      {models.isPending && <Loading />}
      {models.isError && <p role="alert">Could not load the models.</p>}
      {models.data && (
        <>
          <div className="toolbar">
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
            <button
              type="button"
              onClick={() => refresh.mutate({})}
              disabled={refresh.isPending}
              aria-busy={refresh.isPending}
            >
              {refresh.isPending ? 'Refreshing…' : 'Refresh'}
            </button>
          </div>
          {snapshots.isError && <p role="alert">Could not save that. Try again.</p>}
          {refresh.isError && <p role="alert">Could not refresh the models. Try again.</p>}
          {models.data.providers.length === 0 && (
            <p className="missing">Add a Provider's key to list its models.</p>
          )}
          {models.data.providers.map((provider) => (
            <ProviderModels key={provider.provider} provider={provider} />
          ))}
        </>
      )}
    </>
  )
}

function ProviderModels({ provider }: { provider: ProviderModelsRead }) {
  return (
    <>
      <h4>
        {provider.name}{' '}
        {provider.fetched_at && (
          <span className="missing">listed {age(provider.fetched_at)}</span>
        )}
      </h4>
      {provider.refused && <p role="alert">{provider.refused}</p>}
      {provider.models.length === 0 ? (
        <p className="missing">No models listed.</p>
      ) : (
        <ul className="rows" aria-label={`${provider.name} models`}>
          {provider.models.map((model) => (
            <ModelItem key={model.id} model={model} />
          ))}
        </ul>
      )}
    </>
  )
}

function ModelItem({ model }: { model: ModelRead }) {
  const modelsChanged = useModelsChanged()
  const hide = useMutation({ ...hideModelMutation(), onSuccess: modelsChanged })
  const unhide = useMutation({ ...unhideModelMutation(), onSuccess: modelsChanged })
  const path = { provider: model.provider, model_id: model.id }
  const pending = hide.isPending || unhide.isPending

  return (
    <li aria-label={model.display_name}>
      <strong>{model.display_name}</strong> <code>{model.id}</code>{' '}
      {model.snapshot && <Badge>Snapshot</Badge>} {model.hidden && <Badge tone="warn">Hidden</Badge>}
      {model.efforts.length > 0 && <p className="summary">Effort: {model.efforts.join(', ')}</p>}
      <div className="actions">
        <button
          type="button"
          onClick={() => (model.hidden ? unhide : hide).mutate({ path })}
          disabled={pending}
          aria-busy={pending}
        >
          {model.hidden ? 'Offer again' : 'Hide'}
        </button>
      </div>
      {(hide.isError || unhide.isError) && <p role="alert">Could not save that. Try again.</p>}
    </li>
  )
}

function DefaultsSection() {
  const defaults = useQuery(listDefaultsOptions())
  const offered = useQuery(listOfferedModelsOptions())

  return (
    <>
      <h3>Defaults</h3>
      <p>
        The model each step runs with, and its effort where the model has one. A run takes its
        step's default when it is queued, and never switches to another model on its own.
      </p>
      {(defaults.isPending || offered.isPending) && <Loading />}
      {(defaults.isError || offered.isError) && <p role="alert">Could not load the defaults.</p>}
      {defaults.data && offered.data && (
        <ul className="rows" aria-label="Defaults">
          {defaults.data.map((entry) => (
            <DefaultItem key={entry.step} entry={entry} models={offered.data} />
          ))}
        </ul>
      )}
    </>
  )
}

function DefaultItem({ entry, models }: { entry: DefaultRead; models: OfferedModelRead[] }) {
  const defaultsChanged = useDefaultsChanged()
  // Without a default yet, the picker starts at the step's recommended choice
  const [choice, setChoice] = useState<ModelChoiceBody | null>(entry.choice ?? entry.recommended)
  const valid = validChoice(models, choice)
  const save = useMutation({ ...saveDefaultsMutation(), onSuccess: defaultsChanged })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) save.mutate({ body: { [entry.step]: valid } })
  }

  return (
    <li aria-label={entry.name}>
      <strong>{entry.name}</strong>{' '}
      {entry.choice ? (
        <>
          <ChoiceText choice={entry.choice} models={models} />
          {sameChoice(entry.choice, entry.recommended) && (
            <>
              {' '}
              <Badge tone="accent">Recommended</Badge>
            </>
          )}
        </>
      ) : (
        <span className="missing">None chosen</span>
      )}
      {entry.recommended && !sameChoice(entry.choice, entry.recommended) && (
        <p className="hint">
          Recommended: <ChoiceText choice={entry.recommended} models={models} />
        </p>
      )}
      {entry.choice && entry.problem && (
        <p role="alert">
          This default cannot be used: {entry.problem}. Runs of this step fail until you choose
          another.
        </p>
      )}
      {entry.choice && entry.unpriced && !entry.problem && (
        <p role="alert">
          {entry.choice.model} has no price, so automatic work on this step waits: it never calls a
          model whose cost is unknown. Add its price under Model prices, or choose another model.
          Runs you start yourself go ahead.
        </p>
      )}
      {valid ? (
        <form onSubmit={submit}>
          <ModelChoiceFields models={models} value={valid} onChange={setChoice} />
          <div className="actions">
            <button type="submit" disabled={save.isPending} aria-busy={save.isPending}>
              Save
            </button>
          </div>
          {save.isError && (
            <p role="alert">{refusal(save.error) ?? 'Could not save the default. Try again.'}</p>
          )}
        </form>
      ) : (
        <p className="missing">No models are offered: add a Provider's key, or offer one again.</p>
      )}
    </li>
  )
}

function SearchProvidersSection() {
  const searchProviders = useQuery(listSearchProvidersOptions())

  return (
    <>
      <h3>Search Providers</h3>
      <p>
        The companies whose web search Discovery runs your Searches on, with your API key for
        each. Discovery uses every one that has a key and is not off: start with Serper, and add
        Brave to find some companies Serper misses. Serper is searched through daily and Brave
        weekly unless you choose otherwise; off pauses one and keeps its key. A key is checked with
        one search, which counts as use on your plan, before it is saved, and is never shown in
        full again.
      </p>
      <p className="hint">
        Each Search's first run on an ATS is a Full Sweep, which finds pages however old. After it,
        Serper runs cheaper Fresh Runs, which ask only for pages published recently (the past week
        unless you choose otherwise), and a Full Sweep every 4 weeks; when both are due only the
        Full Sweep runs. A filter shorter than how often a Target Title, an ATS or Serper is
        searched would miss days, so it is refused. Brave runs Full Sweeps only, as its filter hides
        most ATS results. Each page read is one request: Serper reads up to 6 pages of 10 results
        and Brave 2 of 20 unless you choose otherwise.
      </p>
      <p className="hint">
        Each Search Provider has a Monthly Cap in requests, 2,000 on Serper and 900 on Brave
        unless you choose otherwise or turn it off. A run is started only while its pages fit in
        what is left of the month; once they do not, its Search Runs wait until the next month,
        while the other Search Provider goes on. Key checks count too. A change to how often,
        how many pages, the filter or Full Sweeps, here or for an ATS below, is saved only when
        you press Save, so that you can see first what a month would use.
      </p>
      <CapNotices />
      {searchProviders.isPending && <Loading />}
      {searchProviders.isError && <p role="alert">Could not load the Search Providers.</p>}
      {searchProviders.data && (
        <>
          {!searchProviders.data.some((each) => each.key) && (
            <p className="missing">No key is set, so Discovery makes no searches.</p>
          )}
          {searchProviders.data.some((each) => each.key) &&
            !searchProviders.data.some((each) => each.key && each.frequency !== 'off') && (
              <p className="missing">
                Every Search Provider with a key is off, so Discovery makes no searches.
              </p>
            )}
          <ul className="rows" aria-label="Search Providers">
            {searchProviders.data.map((each) => (
              <SearchProviderItem key={each.search_provider} searchProvider={each} />
            ))}
          </ul>
          <RequestsEstimate searchProviders={searchProviders.data} />
        </>
      )}
    </>
  )
}

/** Refetch everything a saved Discovery setting changes: the Search Providers, this month's
 * requests and the month's estimate. */
function useDiscoverySaved() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: listSearchProvidersQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listSearchRequestsQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listAtsFrequenciesQueryKey() })
    void queryClient.invalidateQueries({ queryKey: [ESTIMATE] })
  }
}

const ESTIMATE = 'estimateSearchRequests'

/** The month's requests per Search Provider for the settings in `draft`, laid over the saved
 * ones. */
function useEstimate(draft: EstimateDraft, enabled = true) {
  return useQuery({
    queryKey: [ESTIMATE, draft],
    queryFn: async ({ signal }) => {
      const { data } = await estimateSearchRequests({ body: draft, signal, throwOnError: true })
      return data
    },
    enabled,
    placeholderData: (previous) => previous,
  })
}

/** What a month of Discovery would make through each Search Provider at the settings on
 * screen, saved or not, next to what the saved ones would. */
function RequestsEstimate({ searchProviders }: { searchProviders: SearchProviderRead[] }) {
  const { draft } = useDiscoveryDraft()
  const changed = hasChanges(draft)
  const onScreen = useEstimate(draft)
  const saved = useEstimate({}, changed)

  return (
    <section aria-label="A month of searches">
      <h4>A month of searches</h4>
      <p className="hint">
        What 30 days of Discovery would make at the settings on screen, saved or not, at a
        request a page: the pages past runs on each ATS read on average, or each run's pages
        before any ran. Retries are not foreseen, though they count toward this month's
        requests. Target Titles are searched as often as the Screening Rules say.
      </p>
      {onScreen.isError && <p role="alert">Could not estimate a month of searches.</p>}
      {onScreen.data && (
        <ul className="rows">
          {onScreen.data.map((each) => {
            const provider = searchProviders.find((p) => p.search_provider === each.search_provider)
            const name = provider?.name ?? each.search_provider
            const cap = provider?.monthly_cap ?? null
            const asSaved = saved.data?.find((s) => s.search_provider === each.search_provider)
            return (
              <li key={each.search_provider} aria-label={`${name} a month`}>
                <strong>{name}</strong>{' '}
                {each.in_use ? (
                  <>
                    about {each.requests} requests a month, in {each.runs} runs
                    {changed && asSaved && <> ({asSaved.requests} as saved)</>}
                    {cap !== null && each.requests > cap && (
                      <p className="missing">
                        More than its Monthly Cap of {cap}: some runs would wait for the next
                        month.
                      </p>
                    )}
                  </>
                ) : (
                  <span className="hint">not searched through: no key, or off</span>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

/** How old a page a Fresh Run asks for at most, as the user reads it. */
const FRESHNESS_NAMES: Record<Freshness, string> = {
  past_day: 'Past day',
  past_week: 'Past week',
  past_month: 'Past month',
  none: 'Any time (no filter)',
}

/** How often a Full Sweep runs, as the user reads it, from the least often. */
const FULL_SWEEP_NAMES: Record<FullSweepFrequency, string> = {
  off: 'Off (first run only)',
  every_8_weeks: 'Every 8 weeks',
  every_4_weeks: 'Every 4 weeks',
  every_2_weeks: 'Every 2 weeks',
  every_week: 'Every week',
}

/** The pages a run may read, 1 to 10, as the user reads them. */
const PAGE_NAMES: Record<string, string> = Object.fromEntries(
  Array.from({ length: 10 }, (_, index) => [String(index + 1), String(index + 1)]),
)

function SearchProviderItem({ searchProvider }: { searchProvider: SearchProviderRead }) {
  const queryClient = useQueryClient()
  const saved = useDiscoverySaved()
  const keyChanged = () => {
    void queryClient.invalidateQueries({ queryKey: listSearchProvidersQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listSearchRequestsQueryKey() })
    void queryClient.invalidateQueries({ queryKey: [ESTIMATE] })
  }
  const { draft, setProviderFrequency, setPages } = useDiscoveryDraft()
  const provider = searchProvider.search_provider
  // A refused key's check counts toward this month's requests too
  const save = useMutation({ ...saveSearchProviderKeyMutation(), onSettled: keyChanged })
  const remove = useMutation({ ...removeSearchProviderKeyMutation(), onSuccess: keyChanged })
  const often = useMutation({
    ...saveSearchProviderFrequencyMutation(),
    onSuccess: () => {
      setProviderFrequency(provider, undefined)
      saved()
    },
  })
  const pages = useMutation({
    ...saveSearchProviderPagesMutation(),
    onSuccess: () => {
      setPages(provider, undefined)
      saved()
    },
  })
  const path = { search_provider: provider }
  const name = searchProvider.name
  const draftPages = draft.pages?.[provider]

  return (
    <KeyItem
      name={name}
      storedKey={searchProvider.key}
      saveKey={(api_key) => save.mutateAsync({ path, body: { api_key } })}
      removeKey={() => remove.mutateAsync({ path })}
      removing="Discovery stops searching with it. With no key left, it makes no searches."
      note={
        <>
          <DraftPicker
            label={`Search through ${name}`}
            names={FREQUENCY_NAMES}
            saved={searchProvider.frequency}
            draft={draft.frequencies?.[provider]}
            onDraft={(frequency) => {
              often.reset()
              setProviderFrequency(provider, frequency)
            }}
            onSave={(frequency) => often.mutate({ path, body: { frequency } })}
            saving={often.isPending}
            justSaved={often.isSuccess}
            failed={
              often.isError
                ? (refusal(often.error) ?? 'Could not save how often. Try again.')
                : null
            }
          />
          <DraftPicker
            label={`Pages read per run on ${name}`}
            names={PAGE_NAMES}
            saved={String(searchProvider.pages)}
            draft={draftPages === undefined ? undefined : String(draftPages)}
            onDraft={(value) => {
              pages.reset()
              setPages(provider, value === undefined ? undefined : Number(value))
            }}
            onSave={(value) => pages.mutate({ path, body: { pages: Number(value) } })}
            saving={pages.isPending}
            justSaved={pages.isSuccess}
            failed={
              pages.isError
                ? (refusal(pages.error) ?? 'Could not save the pages. Try again.')
                : null
            }
          />
          {searchProvider.fresh_runs && (
            <FreshRunPickers name={name} freshRuns={searchProvider.fresh_runs} onSaved={saved} />
          )}
          <MonthlyCapForm searchProvider={searchProvider} onSaved={saved} />
        </>
      }
    />
  )
}

/** This month's requests through a Search Provider, against its Monthly Cap. */
function RequestsThisMonth({ usage }: { usage: SearchRequestsRead }) {
  const held = usage.held > 0 ? `, and ${usage.held} held by runs not reported yet` : ''
  return (
    <div className="hint">
      This month: {usage.requests} requests used{held}
      {usage.monthly_cap === null
        ? ', with no Monthly Cap'
        : ` of its Monthly Cap of ${usage.monthly_cap}, ${usage.left} left`}
      .
    </div>
  )
}

/** A Search Provider's Monthly Cap in requests, or none, saved with its button, with this
 * month's requests. */
function MonthlyCapForm({
  searchProvider,
  onSaved,
}: {
  searchProvider: SearchProviderRead
  onSaved: () => void
}) {
  const usage = useQuery(listSearchRequestsOptions())
  const saved = searchProvider.monthly_cap
  const [capped, setCapped] = useState(saved !== null)
  const [count, setCount] = useState(String(saved ?? ''))
  const save = useMutation({ ...saveSearchProviderMonthlyCapMutation(), onSuccess: onSaved })
  const name = searchProvider.name
  const cap = Number(count)
  const valid = !capped || (count.trim() !== '' && Number.isInteger(cap) && cap >= 1)
  const mine = usage.data?.find((each) => each.search_provider === searchProvider.search_provider)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) {
      save.mutate({
        path: { search_provider: searchProvider.search_provider },
        body: { monthly_cap: capped ? cap : null },
      })
    }
  }

  return (
    <form onSubmit={submit} aria-label={`Monthly Cap on ${name}`}>
      {mine && <RequestsThisMonth usage={mine} />}
      <label className="check">
        <input
          type="checkbox"
          checked={capped}
          onChange={(event) => {
            setCapped(event.target.checked)
            save.reset()
          }}
        />
        Monthly Cap on {name}
      </label>
      <label>
        Requests a month
        <input
          type="number"
          min={1}
          step={1}
          required={capped}
          disabled={!capped}
          value={count}
          onChange={(event) => {
            setCount(event.target.value)
            save.reset()
          }}
        />
      </label>
      <div className="actions">
        <button type="submit" disabled={!valid || save.isPending} aria-busy={save.isPending}>
          Save cap
        </button>
        {save.isSuccess && <span className="hint">Saved</span>}
      </div>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not save the cap. Try again.'}</p>
      )}
    </form>
  )
}

/** How a Search Provider runs Fresh Runs and Full Sweeps, each saved when the user says. */
function FreshRunPickers({
  name,
  freshRuns,
  onSaved,
}: {
  name: string
  freshRuns: NonNullable<SearchProviderRead['fresh_runs']>
  onSaved: () => void
}) {
  const { draft, setFreshness, setFullSweep } = useDiscoveryDraft()
  const freshness = useMutation({
    ...saveSerperFreshnessMutation(),
    onSuccess: () => {
      setFreshness(undefined)
      onSaved()
    },
  })
  const fullSweep = useMutation({
    ...saveSerperFullSweepMutation(),
    onSuccess: () => {
      setFullSweep(undefined)
      onSaved()
    },
  })

  return (
    <>
      <DraftPicker
        label={`Fresh Runs on ${name} ask for pages from`}
        names={FRESHNESS_NAMES}
        saved={freshRuns.freshness}
        draft={draft.freshness ?? undefined}
        onDraft={(value) => {
          freshness.reset()
          setFreshness(value)
        }}
        onSave={(value) => freshness.mutate({ body: { freshness: value } })}
        saving={freshness.isPending}
        justSaved={freshness.isSuccess}
        failed={
          freshness.isError
            ? (refusal(freshness.error) ?? 'Could not save the filter. Try again.')
            : null
        }
      />
      <DraftPicker
        label={`Full Sweeps on ${name}`}
        names={FULL_SWEEP_NAMES}
        saved={freshRuns.full_sweep}
        draft={draft.full_sweep ?? undefined}
        onDraft={(value) => {
          fullSweep.reset()
          setFullSweep(value)
        }}
        onSave={(value) => fullSweep.mutate({ body: { full_sweep: value } })}
        saving={fullSweep.isPending}
        justSaved={fullSweep.isSuccess}
        failed={
          fullSweep.isError
            ? (refusal(fullSweep.error) ?? 'Could not save how often. Try again.')
            : null
        }
      />
    </>
  )
}

function DiscoverySection() {
  const options = useQuery(getDiscoveryOptionsOptions())

  return (
    <>
      <h3>Discovery</h3>
      <p>
        Each day Discovery adds the companies its Searches find to your Watchlist, in the order
        the Search Providers rank them. A limit spreads a large find over several days, keeping
        each day's Evaluations bounded: companies over it are added by a later day's run.
      </p>
      {options.isPending && <Loading />}
      {options.isError && <p role="alert">Could not load the Discovery settings.</p>}
      {options.data && <CompanyLimitForm saved={options.data.limit_companies_per_run} />}
      <AtsFrequencies />
    </>
  )
}

/** How often Discovery searches each known ATS, saved when the user says. */
function AtsFrequencies() {
  const atss = useQuery(listAtsFrequenciesOptions())

  return (
    <section aria-label="ATSs searched">
      <h4>ATSs searched</h4>
      <p className="hint">
        Each Search runs on each ATS as often as the least frequent of its Target Title (set in the
        Screening Rules), the ATS and the Search Provider, and never when any of them is off. A
        Search that never ran is run on the next daily run. An ATS a Pipeline supports is searched
        every 3 days unless you choose otherwise, and the companies found there join your
        Watchlist; any other is off until you turn it on, weekly say, and what is found there
        becomes Leads.
      </p>
      {atss.isPending && <Loading />}
      {atss.isError && <p role="alert">Could not load the ATSs.</p>}
      {atss.data && (
        <ul className="rows">
          {atss.data.map((each) => (
            <AtsFrequencyItem key={each.name} ats={each} />
          ))}
        </ul>
      )}
    </section>
  )
}

function AtsFrequencyItem({ ats }: { ats: AtsFrequencyRead }) {
  const saved = useDiscoverySaved()
  const { draft, setAtsFrequency } = useDiscoveryDraft()
  const save = useMutation({
    ...saveAtsFrequencyMutation(),
    onSuccess: () => {
      setAtsFrequency(ats.name, undefined)
      saved()
    },
  })

  return (
    <li aria-label={ats.label}>
      <strong>{ats.label}</strong>{' '}
      <span className="badges">
        {ats.supported ? <Badge tone="good">Supported</Badge> : <Badge>Leads only</Badge>}
      </span>
      <DraftPicker
        label={`Search ${ats.label}`}
        names={FREQUENCY_NAMES}
        saved={ats.frequency}
        draft={draft.ats_frequencies?.[ats.name]}
        onDraft={(frequency) => {
          save.reset()
          setAtsFrequency(ats.name, frequency)
        }}
        onSave={(frequency) => save.mutate({ path: { ats: ats.name }, body: { frequency } })}
        saving={save.isPending}
        justSaved={save.isSuccess}
        failed={
          save.isError ? (refusal(save.error) ?? 'Could not save how often. Try again.') : null
        }
      />
    </li>
  )
}

function CompanyLimitForm({ saved }: { saved: number | null }) {
  const queryClient = useQueryClient()
  const [limited, setLimited] = useState(saved !== null)
  const [count, setCount] = useState(String(saved ?? 50))
  const save = useMutation({
    ...saveDiscoveryOptionsMutation(),
    onSuccess: (options) => queryClient.setQueryData(getDiscoveryOptionsQueryKey(), options),
  })
  const limit = Number(count)
  const valid = !limited || (count.trim() !== '' && Number.isInteger(limit) && limit >= 1)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) save.mutate({ body: { limit_companies_per_run: limited ? limit : null } })
  }

  return (
    <form onSubmit={submit} aria-label="Discovery">
      <label className="check">
        <input
          type="checkbox"
          checked={limited}
          onChange={(event) => {
            setLimited(event.target.checked)
            save.reset()
          }}
        />
        Limit companies added per run
      </label>
      <label>
        Companies per run
        <input
          type="number"
          min={1}
          step={1}
          required={limited}
          disabled={!limited}
          value={count}
          onChange={(event) => {
            setCount(event.target.value)
            save.reset()
          }}
        />
      </label>
      <div className="actions">
        <button type="submit" disabled={!valid || save.isPending} aria-busy={save.isPending}>
          Save
        </button>
        {save.isSuccess && <span className="hint">Saved</span>}
      </div>
      {save.isError && <p role="alert">{refusal(save.error) ?? 'Could not save. Try again.'}</p>}
    </form>
  )
}

/** Screening: the model it runs on, the open postings waiting to be screened, and the model's
 * thresholds. */
function ScreeningSection() {
  const screening = useQuery(getScreeningOptions())

  return (
    <>
      <h3>Screening</h3>
      <p>
        Every open posting pulled from a board is screened against your Screening Rules on
        Google's Gemini Decisions API, with your Google key. Postings wait unscreened while there
        is no Google key, and are screened again when your Screening Rules change.
      </p>
      {screening.isPending && <Loading />}
      {screening.isError && <p role="alert">Could not load Screening.</p>}
      {screening.data && (
        <>
          <dl aria-label="Screening">
            <dt>Model</dt>
            <dd>
              <code>{screening.data.model}</code>
            </dd>
            <dt>Waiting to be screened</dt>
            <dd>
              {screening.data.waiting}
              {screening.data.unscreened > 0 &&
                ` (${screening.data.unscreened} never screened yet)`}
              {!screening.data.has_google_key && (
                <span className="missing"> Add a Google key to screen them.</span>
              )}
              {screening.data.has_google_key && !screening.data.has_rules && (
                <span className="missing">
                  {' '}
                  Name a Target Title and an Acceptable Location in your Screening Rules.
                </span>
              )}
            </dd>
          </dl>
          <ScreeningTuning screening={screening.data} />
        </>
      )}
    </>
  )
}

function UsageSection() {
  const usage = useQuery(getLlmUsageOptions())

  return (
    <>
      <h3>Usage this month</h3>
      <p>
        The tokens your LLM calls used since the 1st of this month (UTC), and what they cost, per
        Provider, model and step. Every call a Provider answered counts, refused and retried ones
        included. Cached input is counted apart, as it costs less. The cost of a call is unknown
        while its model has no price. <a href="#/costs">Costs</a> shows where it went, and past
        months.
      </p>
      {usage.isPending && <Loading />}
      {usage.isError && <p role="alert">Could not load this month's usage.</p>}
      {usage.data &&
        (usage.data.tokens.length === 0 ? (
          <p className="hint">No LLM calls yet this month.</p>
        ) : (
          <table aria-label="Tokens used this month">
            <thead>
              <tr>
                <th>Provider</th>
                <th>Model</th>
                <th>Step</th>
                <th>Calls</th>
                <th>Input</th>
                <th>Cache read</th>
                <th>Cache write</th>
                <th>Output</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {usage.data.tokens.map((row) => (
                <UsageRow key={`${row.provider} ${row.model} ${row.step}`} row={row} />
              ))}
            </tbody>
          </table>
        ))}
    </>
  )
}

function UsageRow({ row }: { row: TokensUsedRead }) {
  const count = (value: number | null) => (value === null ? '–' : value.toLocaleString())
  return (
    <tr>
      <td>{PROVIDER_NAMES[row.provider]}</td>
      <td>{row.model}</td>
      <td>{STEP_NAMES[row.step]}</td>
      <td>{count(row.calls)}</td>
      <td>{count(row.input_tokens)}</td>
      <td>{count(row.cache_read_tokens)}</td>
      <td>{count(row.cache_write_tokens)}</td>
      <td>{count(row.output_tokens)}</td>
      <td>{costText(row)}</td>
    </tr>
  )
}

/** A model choice as text: the model's name when it is offered, its id and the effort. */
function ChoiceText({ choice, models }: { choice: ModelChoiceBody; models: OfferedModelRead[] }) {
  const model = offeredModel(models, choice)
  return (
    <span>
      {model ? `${model.display_name} ` : ''}
      <code>{choice.model}</code>,{' '}
      {choice.effort ? `effort ${choice.effort}` : 'Provider default effort'}
    </span>
  )
}

/** Saves a key with `saveKey`, which resolves once the company it is for accepts the key; shows
 * the reason if it does not. */
function KeyForm({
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

/** The only screen until the app is set up: first a Provider and its key, then the model every
 * step starts with. */
export function SetupScreen({ hasProvider }: { hasProvider: boolean }) {
  return (
    <main className="setup">
      <h1>
        <span className="brand-mark" aria-hidden="true">
          ◆
        </span>{' '}
        Set up Job Scout
      </h1>
      {hasProvider ? <DefaultsSetup /> : <ProviderSetup />}
    </main>
  )
}

/** One model and effort, saved as the default of every step that has none yet; a step that
 * already has one (its recommended choice, set when its Provider's key was saved) keeps it. */
function DefaultsSetup() {
  const defaultsChanged = useDefaultsChanged()
  const offered = useQuery(listOfferedModelsOptions())
  const defaults = useQuery(listDefaultsOptions())
  const [choice, setChoice] = useState<ModelChoiceBody | null>(null)
  const valid = validChoice(offered.data ?? [], choice)
  const save = useMutation({ ...saveDefaultsMutation(), onSuccess: defaultsChanged })
  const chosen = defaults.data?.filter((entry) => entry.choice) ?? []
  const unchosen = defaults.data?.filter((entry) => !entry.choice) ?? []

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) {
      const body: DefaultsSave = {}
      for (const entry of unchosen) body[entry.step] = valid
      save.mutate({ body })
    }
  }

  return (
    <>
      <h2>Choose a default model</h2>
      {!defaults.isPending && (
        <p>
          {chosen.length > 0
            ? 'The model, and its effort where it has one, for the other steps. The steps listed below keep theirs.'
            : 'The model, and its effort where it has one, that reads, evaluates and writes.'}{' '}
          You can choose another for each step later in Settings: a cheaper one for writing search
          words, say.
        </p>
      )}
      {(offered.isPending || defaults.isPending) && <Loading />}
      {(offered.isError || defaults.isError) && <p role="alert">Could not load the models.</p>}
      {chosen.length > 0 && offered.data && (
        <ul className="rows" aria-label="Already chosen">
          {chosen.map((entry) => (
            <li key={entry.step} aria-label={entry.name}>
              <strong>{entry.name}</strong>{' '}
              {entry.choice && <ChoiceText choice={entry.choice} models={offered.data} />}
              {sameChoice(entry.choice, entry.recommended) && (
                <>
                  {' '}
                  <Badge tone="accent">Recommended</Badge>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {offered.data && !valid && (
        <p className="missing">Your Provider lists no model the app can use.</p>
      )}
      {valid && <MissingPrice choice={valid} />}
      {valid && defaults.data && (
        <form className="panel" onSubmit={submit}>
          <ModelChoiceFields models={offered.data ?? []} value={valid} onChange={setChoice} />
          <div className="actions">
            <button type="submit" disabled={save.isPending} aria-busy={save.isPending}>
              {save.isPending
                ? 'Saving…'
                : chosen.length > 0
                  ? 'Use for the other steps'
                  : 'Use for every step'}
            </button>
          </div>
          {save.isError && (
            <p role="alert">{refusal(save.error) ?? 'Could not save the default. Try again.'}</p>
          )}
        </form>
      )}
    </>
  )
}

/** Pick a Provider and give its key. */
function ProviderSetup() {
  const keyChanged = useKeyChanged()
  const providers = useQuery(listProvidersOptions())
  const save = useMutation({ ...saveProviderKeyMutation(), onSuccess: keyChanged })
  const available = providers.data?.filter((provider) => provider.available) ?? []
  const [chosen, setChosen] = useState<Provider | null>(null)
  const provider = available.find((p) => p.provider === chosen) ?? available[0]

  return (
    <>
      <p>
        Job Scout reads, evaluates and writes with an LLM. Add an API key for a Provider to start;
        you can add more, or change it, later in Settings.
      </p>
      {providers.isPending && <Loading />}
      {providers.isError && <p role="alert">Could not load the Providers.</p>}
      {provider && (
        <div className="panel">
          <label>
            Provider
            <select
              value={provider.provider}
              onChange={(event) => setChosen(event.target.value as Provider)}
            >
              {available.map((p) => (
                <option key={p.provider} value={p.provider}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <KeyForm
            key={provider.provider}
            name={provider.name}
            saveKey={(api_key) =>
              save.mutateAsync({ path: { provider: provider.provider }, body: { api_key } })
            }
          />
        </div>
      )}
    </>
  )
}
