import { useQueryClient } from '@tanstack/react-query'
import {
  getActivityQueryKey,
  getScreeningQueryKey,
  getSetupQueryKey,
  getStageSwitchesQueryKey,
  listAtsFrequenciesQueryKey,
  listDefaultsQueryKey,
  listModelPricesQueryKey,
  listModelsQueryKey,
  listOfferedModelsQueryKey,
  listProvidersQueryKey,
  listSearchProvidersQueryKey,
  listSearchRequestsQueryKey,
  listWaitsQueryKey,
} from '../api/@tanstack/react-query.gen'
import type { ProviderRead, StageSwitchesRead } from '../api/types.gen'

// What each saved change is asked for again after: everything on screen it can change

/** Every change to a key can set the app up, or undo it, so the setup gate asks again; a
 * saved key also lists its Provider's models, and a removed one takes them away. */
export function useKeyChanged() {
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

/** Saying which tier the Google key is on shows with the key, and in the pace of Screening.
 * Asked for again even when saving failed: only then is it known what is saved. */
export function usePaidTierSaved() {
  const queryClient = useQueryClient()
  return {
    onSuccess: (saved: ProviderRead) => {
      queryClient.setQueryData<ProviderRead[]>(listProvidersQueryKey(), (before) =>
        before?.map((each) => (each.provider === saved.provider ? saved : each)),
      )
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: listProvidersQueryKey() })
      void queryClient.invalidateQueries({ queryKey: getScreeningQueryKey() })
    },
  }
}

/** Every change to the models offered shows in Settings and in every picker, and can make a
 * step's default usable or not. */
export function useModelsChanged() {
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
export function useDefaultsChanged() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listDefaultsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: getSetupQueryKey() }),
    ])
}

/** Switching a stage on or off marks it in Settings, and holds or releases work: how it all
 * stands, what waits, and how many postings are still to be screened. */
export function useStageSwitched() {
  const queryClient = useQueryClient()
  return (switches: StageSwitchesRead) => {
    queryClient.setQueryData(getStageSwitchesQueryKey(), switches)
    void queryClient.invalidateQueries({ queryKey: getActivityQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listWaitsQueryKey() })
    void queryClient.invalidateQueries({ queryKey: getScreeningQueryKey() })
  }
}

/** Refetch everything a saved Discovery setting changes: the Search Providers, this month's
 * requests and the month's estimate. */
export function useDiscoverySaved() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: listSearchProvidersQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listSearchRequestsQueryKey() })
    void queryClient.invalidateQueries({ queryKey: listAtsFrequenciesQueryKey() })
    void queryClient.invalidateQueries({ queryKey: [ESTIMATE] })
  }
}

/** The key of the month's estimates of searches. */
export const ESTIMATE = 'estimateSearchRequests'
