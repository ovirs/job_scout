import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  getDiscoveryOptionsOptions,
  getDiscoveryOptionsQueryKey,
  getFirstRunBudgetOptions,
  getScreeningOptions,
  listAtsFrequenciesOptions,
  listSearchProvidersOptions,
  saveAtsFrequencyMutation,
  saveDiscoveryOptionsMutation,
  saveFirstRunBudgetMutation,
  saveSearchProviderFrequencyMutation,
  saveSearchProviderPagesMutation,
  saveSerperFreshnessMutation,
  saveSerperFullSweepMutation,
} from '../api/@tanstack/react-query.gen'
import { estimateSearchRequests } from '../api/sdk.gen'
import type {
  AtsFrequencyRead,
  EstimateDraft,
  Freshness,
  FullSweepFrequency,
  SearchProviderRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { DraftPicker, FREQUENCY_NAMES } from '../FrequencyPicker'
import { callCount, spentOfBudget } from '../ModelPrices'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { hasChanges, useDiscoveryDraft } from './DiscoveryDraft'
import { DollarLimitForm } from './limits'
import { Advanced, Field, Help, Meter } from './pieces'
import { ESTIMATE, useDiscoverySaved } from './saved'
import { DiscoveryThresholdsForm } from './ScreeningTuning'
import { sectionHref } from './sections'
import { StepDefault } from './StepDefault'

/** How Discovery searches, what a month of it would take, and what First Runs may cost. */
export function DiscoverSection() {
  const searchProviders = useQuery(listSearchProvidersOptions())
  const atss = useQuery(listAtsFrequenciesOptions())
  const options = useQuery(getDiscoveryOptionsOptions())
  const screening = useQuery(getScreeningOptions())

  return (
    <>
      <h3>Discover</h3>
      <p className="hint">
        Finds companies by running your Searches on the web, and adds them to your Watchlist. A
        change to how it searches is saved only when you press Save, so that you can see first
        what a month would take.
      </p>
      <Field label="What it looks for" say="Your Target Titles and Acceptable Locations">
        <a href="#/screening-rules">Screening Rules</a>
      </Field>
      <Field label="Search Providers" say="The companies whose web search it uses">
        {searchProviders.isPending && <Loading />}
        {searchProviders.isError && <p role="alert">Could not load the Search Providers.</p>}
        {searchProviders.data?.map((each) => (
          <SearchedThrough key={each.search_provider} searchProvider={each} />
        ))}
        <p className="hint">
          A <strong>Fresh Run</strong> asks only for recently published pages, so it is cheaper. A{' '}
          <strong>Full Sweep</strong> finds pages however old, so it also catches companies whose
          jobs went up long ago.
        </p>
        <Help label="How often each one runs">
          <p>
            A Search's first run on an ATS is always a Full Sweep. After it, Serper makes Fresh
            Runs, with a Full Sweep every so often; when both are due, only the Full Sweep runs.
            Fresh Runs that look back less far than a Target Title, an ATS or Serper is searched
            would miss days, so that is refused. Brave makes Full Sweeps only, as its filter hides
            most ATS results. Each page read is one request. Off pauses a Search Provider and
            keeps its key.
          </p>
        </Help>
      </Field>
      <Field label="ATSs" say="The job boards it searches">
        {atss.isPending && <Loading />}
        {atss.isError && <p role="alert">Could not load the ATSs.</p>}
        {atss.data && (
          <ul className="atss" aria-label="ATSs searched">
            {atss.data.map((each) => (
              <AtsItem key={each.name} ats={each} />
            ))}
          </ul>
        )}
        <Help label="How often a Search runs, and what the ATSs give">
          <p>
            Each Search runs on each ATS as often as the least frequent of its Target Title (set in
            the Screening Rules), the ATS and the Search Provider, and never when any of them is
            off. One that never ran is run on the next daily run.
          </p>
          <p>
            Companies found on a supported ATS join your Watchlist, and it is searched every 3 days
            unless you choose otherwise. Any other is off until you turn it on, weekly say, and
            what is found there becomes Leads.
          </p>
        </Help>
      </Field>
      <Field label="A month of searches" say="What this adds up to, saved or not">
        {searchProviders.data && <RequestsEstimate searchProviders={searchProviders.data} />}
      </Field>
      <Field
        label="First Run Budget"
        say="One-off, for the work the first search of each ATS brings in"
      >
        <FirstRunBudget />
        <Help label="What a First Run is">
          <p>
            The first time an ATS is searched, many companies turn up at once, and all their
            postings are screened, and the matching ones read and evaluated. That is the ATS's
            First Run, and it may take several days.
          </p>
          <p>
            What the app spends on it by itself, on every Provider, draws on this one amount, $75
            unless you choose otherwise or turn it off, and not on the Monthly Caps. Once it is
            spent, that work waits until you raise it: no new month renews it. Calls under way
            finish, so it may end slightly past it. Work you start yourself always runs, and counts
            toward the Monthly Caps.
          </p>
        </Help>
      </Field>
      <Field label="New companies" say="Spreads a large find over several days">
        {options.isPending && <Loading />}
        {options.isError && <p role="alert">Could not load the Discovery settings.</p>}
        {options.data && <CompanyLimitForm saved={options.data.limit_companies_per_run} />}
        <p className="hint">
          Each day's run adds the companies found in the order the Search Providers rank them;
          those over the limit are added by a later day's.
        </p>
      </Field>
      <Field label="Search words" say="The model that writes an Acceptable Location's">
        <StepDefault step="location_search_words" />
      </Field>
      {screening.isError && <p role="alert">Could not load the thresholds.</p>}
      {screening.data && (
        <Advanced
          what="Which boards to reject"
          saved={screening.data.discovery_thresholds}
          shipped={
            screening.data.models.find((each) => each.model === screening.data.model)?.discovery
          }
        >
          <DiscoveryThresholdsForm key={screening.data.model} screening={screening.data} />
        </Advanced>
      )}
    </>
  )
}

/** How Discovery searches through one Search Provider, each part saved when the user says. */
function SearchedThrough({ searchProvider }: { searchProvider: SearchProviderRead }) {
  const saved = useDiscoverySaved()
  const { draft, setProviderFrequency, setPages } = useDiscoveryDraft()
  const { search_provider: provider, name, fresh_runs: freshRuns } = searchProvider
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
  const draftPages = draft.pages?.[provider]

  return (
    <div className="searched-through" role="group" aria-label={name}>
      <div>
        <strong>{name}</strong>{' '}
        {!searchProvider.key && (
          <a className="hint" href={sectionHref('accounts')}>
            No key
          </a>
        )}
      </div>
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
          often.isError ? (refusal(often.error) ?? 'Could not save how often. Try again.') : null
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
          pages.isError ? (refusal(pages.error) ?? 'Could not save the pages. Try again.') : null
        }
      />
      {freshRuns ? (
        <FreshRunPickers freshRuns={freshRuns} onSaved={saved} />
      ) : (
        <p className="hint">Always runs Full Sweeps</p>
      )}
    </div>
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

/** How a Search Provider runs Fresh Runs and Full Sweeps, each saved when the user says. */
function FreshRunPickers({
  freshRuns,
  onSaved,
}: {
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
        label="Fresh Runs ask for pages from"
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
        label="Full Sweeps"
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

function AtsItem({ ats }: { ats: AtsFrequencyRead }) {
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
    <>
      {onScreen.isError && <p role="alert">Could not estimate a month of searches.</p>}
      {onScreen.data && (
        <ul className="estimate" aria-label="A month of searches">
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
                    <Meter used={each.requests} limit={cap} />
                    {cap !== null && each.requests > cap && (
                      <p className="missing">
                        More than its Monthly Cap of {cap}: some runs would wait for the next
                        month. <a href={sectionHref('accounts')}>Change it in Accounts</a>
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
      <Help label="How this is worked out">
        <p>
          What 30 days of Discovery would make at the settings on screen, saved or not, at a
          request a page: the pages past runs on each ATS read on average, or each run's pages
          before any ran. Retries are not foreseen, though they count toward this month's
          requests. Target Titles are searched as often as the Screening Rules say.
        </p>
      </Help>
    </>
  )
}

/** The one amount all First Runs may cost, and what they spent of it. */
function FirstRunBudget() {
  const queryClient = useQueryClient()
  const budget = useQuery(getFirstRunBudgetOptions())
  const save = useMutation({
    ...saveFirstRunBudgetMutation(),
    // The work an earlier budget held may resume, on any page
    onSuccess: () => queryClient.invalidateQueries(),
  })

  if (budget.isPending) return <Loading />
  if (budget.isError) return <p role="alert">Could not load the First Run Budget.</p>
  const { spent } = budget.data
  return (
    <DollarLimitForm
      name="First Run Budget"
      amountLabel="Dollars for all First Runs"
      noun="budget"
      saved={budget.data.budget}
      save={save}
      onSave={(amount) => save.mutate({ body: { budget: amount } })}
    >
      <div className="hint">
        Spent: {spentOfBudget(budget.data)}, for {callCount(spent)}.
        {spent.unknown_cost_calls > 0 &&
          ' A call whose cost is unknown counts once its model has a price.'}
        <Meter used={spent.cost ?? 0} limit={budget.data.budget} />
      </div>
    </DollarLimitForm>
  )
}

/** The most companies a day's run adds, or no limit. */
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
    <form onSubmit={submit} aria-label="New companies">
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
