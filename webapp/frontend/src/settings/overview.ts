import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import {
  getFirstRunBudgetOptions,
  getLlmUsageOptions,
  getScreeningOptions,
  getStageSwitchesOptions,
  listAtsFrequenciesOptions,
  listDefaultsOptions,
  listDefaultsQueryKey,
  listModelPricesOptions,
  listModelPricesQueryKey,
  listModelsOptions,
  listProvidersOptions,
  listSearchProvidersOptions,
  listSearchRequestsOptions,
  listWaitsOptions,
} from '../api/@tanstack/react-query.gen'
import type {
  AtsFrequencyRead,
  CallStep,
  DefaultRead,
  FirstRunBudgetRead,
  LlmUsageRead,
  ModelPricesRead,
  ModelsRead,
  ProviderRead,
  ScreeningRead,
  SearchProviderRead,
  SearchRequestsRead,
  SpentRead,
  StageSwitchesRead,
  Step,
  WaitRead,
} from '../api/types.gen'
import type { Stage } from './sections'

/** How the app is set up and what it used this month, across the sections; each part is
 * undefined until it loads. */
export type Overview = {
  providers?: ProviderRead[]
  models?: ModelsRead
  prices?: ModelPricesRead
  defaults?: DefaultRead[]
  searchProviders?: SearchProviderRead[]
  requests?: SearchRequestsRead[]
  atss?: AtsFrequencyRead[]
  screening?: ScreeningRead
  budget?: FirstRunBudgetRead
  usage?: LlmUsageRead
  waits?: WaitRead[]
  switches?: StageSwitchesRead
}

/** The overview, and whether any part of it could not be loaded. */
export function useOverview(): { overview: Overview; failed: boolean } {
  const providers = useQuery(listProvidersOptions())
  const models = useQuery(listModelsOptions())
  const prices = useQuery(listModelPricesOptions())
  const defaults = useQuery(listDefaultsOptions())
  const searchProviders = useQuery(listSearchProvidersOptions())
  const requests = useQuery(listSearchRequestsOptions())
  const atss = useQuery(listAtsFrequenciesOptions())
  const screening = useQuery(getScreeningOptions())
  const budget = useQuery(getFirstRunBudgetOptions())
  const usage = useQuery(getLlmUsageOptions())
  const waits = useQuery(listWaitsOptions())
  const switches = useQuery(getStageSwitchesOptions())
  useReadAgainOnNewListing(models.data)
  return {
    overview: {
      providers: providers.data,
      models: models.data,
      prices: prices.data,
      defaults: defaults.data,
      searchProviders: searchProviders.data,
      requests: requests.data,
      atss: atss.data,
      screening: screening.data,
      budget: budget.data,
      usage: usage.data,
      waits: waits.data,
      switches: switches.data,
    },
    failed: [
      providers,
      models,
      prices,
      defaults,
      searchProviders,
      requests,
      atss,
      screening,
      budget,
      usage,
      waits,
      switches,
    ].some((query) => query.isError),
  }
}

/** Asking for the models fetches a listing a day old anew, while the defaults and the prices are
 * read from the listing as it was. So they are asked for again once a new one arrives; a request
 * already under way is dropped, since it may have read the old one. */
function useReadAgainOnNewListing(models: ModelsRead | undefined) {
  const queryClient = useQueryClient()
  const listed = models?.providers.map((each) => `${each.provider} ${each.fetched_at}`).join()
  useEffect(() => {
    if (listed === undefined) return
    for (const queryKey of [listDefaultsQueryKey(), listModelPricesQueryKey()])
      void queryClient
        .cancelQueries({ queryKey })
        .then(() => queryClient.invalidateQueries({ queryKey }))
  }, [listed, queryClient])
}

/** The step whose default model a stage runs on, for each stage that runs on one. */
export const STEP_OF_STAGE = {
  read: 'extraction',
  evaluate: 'evaluation',
  write: 'cover_letter',
} as const satisfies Partial<Record<Stage, Step>>

/** The steps whose calls a stage makes. */
const CALLS_OF_STAGE: Record<Stage, CallStep[]> = {
  discover: ['location_search_words', 'board_check'],
  screen: ['screening'],
  read: ['extraction'],
  evaluate: ['evaluation'],
  write: ['cover_letter'],
}

/** What this month's calls cost, those of a stage or, with none given, them all. */
export function spentThisMonth(usage: LlmUsageRead, stage?: Stage): SpentRead {
  const rows = usage.tokens.filter(
    (row) => stage === undefined || CALLS_OF_STAGE[stage].includes(row.step),
  )
  const known = rows.filter((row) => row.cost !== null)
  return {
    calls: rows.reduce((sum, row) => sum + row.calls, 0),
    // Unknown, not nothing, while no call's cost is known
    cost:
      rows.length > 0 && known.length === 0
        ? null
        : known.reduce((sum, row) => sum + (row.cost ?? 0), 0),
    unknown_cost_calls: rows.reduce((sum, row) => sum + row.unknown_cost_calls, 0),
  }
}

/** Why Discovery makes no searches as it is set up, if it makes none. */
export function notSearching({
  searchProviders,
  atss,
}: Overview): 'no_key' | 'providers_off' | 'atss_off' | null {
  if (searchProviders) {
    const withKey = searchProviders.filter((each) => each.key)
    if (withKey.length === 0) return 'no_key'
    if (withKey.every((each) => each.frequency === 'off')) return 'providers_off'
  }
  return atss?.every((each) => each.frequency === 'off') ? 'atss_off' : null
}

/** What a stage runs on, in a few words; null until that is loaded. */
export function runsOn(stage: Stage, overview: Overview): string | null {
  switch (stage) {
    case 'discover': {
      const { searchProviders, atss } = overview
      if (!searchProviders || !atss) return null
      if (notSearching(overview)) return 'Not searching'
      return searchProviders
        .filter((each) => each.key && each.frequency !== 'off')
        .map((each) => each.name)
        .join(' + ')
    }
    case 'screen':
      return overview.screening?.model ?? null
    default: {
      const step = STEP_OF_STAGE[stage]
      const entry = overview.defaults?.find((each) => each.step === step)
      if (!entry) return null
      const { choice } = entry
      if (!choice) return 'No model chosen'
      const listed = overview.models?.providers
        .find((each) => each.provider === choice.provider)
        ?.models.find((each) => each.id === choice.model)
      const name = listed?.display_name ?? choice.model
      return choice.effort ? `${name}, ${choice.effort}` : name
    }
  }
}
