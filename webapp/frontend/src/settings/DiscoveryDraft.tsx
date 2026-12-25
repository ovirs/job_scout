import { createContext, type ReactNode, useContext, useState } from 'react'
import type {
  EstimateDraft,
  Freshness,
  Frequency,
  FullSweepFrequency,
  SearchProvider,
} from '../api/types.gen'

/** Discovery's settings changed on screen and not saved yet, which the month's estimate is
 * made for: each one left out is as saved. */
type DraftChanges = {
  setProviderFrequency: (provider: SearchProvider, frequency: Frequency | undefined) => void
  setPages: (provider: SearchProvider, pages: number | undefined) => void
  setFreshness: (freshness: Freshness | undefined) => void
  setFullSweep: (fullSweep: FullSweepFrequency | undefined) => void
  setAtsFrequency: (ats: string, frequency: Frequency | undefined) => void
}

type Draft = { draft: EstimateDraft } & DraftChanges

const DraftContext = createContext<Draft | null>(null)

/** The record with `key` set to `value`, or without it when `value` is undefined. */
function withEntry<K extends string, V>(
  record: Partial<Record<K, V>> | undefined,
  key: K,
  value: V | undefined,
): Partial<Record<K, V>> {
  const next: Partial<Record<K, V>> = { ...record }
  if (value === undefined) delete next[key]
  else next[key] = value
  return next
}

/** Holds the Discovery settings changed on screen and not saved yet, for the pickers that
 * change them and the estimate that weighs them. */
export function DiscoveryDraftProvider({ children }: { children: ReactNode }) {
  const [draft, setDraft] = useState<EstimateDraft>({})
  const value: Draft = {
    draft,
    setProviderFrequency: (provider, frequency) =>
      setDraft((d) => ({ ...d, frequencies: withEntry(d.frequencies, provider, frequency) })),
    setPages: (provider, pages) =>
      setDraft((d) => ({ ...d, pages: withEntry(d.pages, provider, pages) })),
    setFreshness: (freshness) => setDraft((d) => ({ ...d, freshness: freshness ?? null })),
    setFullSweep: (fullSweep) => setDraft((d) => ({ ...d, full_sweep: fullSweep ?? null })),
    setAtsFrequency: (ats, frequency) =>
      setDraft((d) => ({
        ...d,
        ats_frequencies: withEntry(d.ats_frequencies, ats, frequency) as Record<
          string,
          Frequency
        >,
      })),
  }
  return <DraftContext.Provider value={value}>{children}</DraftContext.Provider>
}

export function useDiscoveryDraft(): Draft {
  const draft = useContext(DraftContext)
  if (draft === null) throw new Error('useDiscoveryDraft needs a DiscoveryDraftProvider')
  return draft
}

/** Whether anything is changed and not saved yet. */
export function hasChanges(draft: EstimateDraft): boolean {
  return (
    Object.keys(draft.frequencies ?? {}).length > 0 ||
    Object.keys(draft.pages ?? {}).length > 0 ||
    Object.keys(draft.ats_frequencies ?? {}).length > 0 ||
    (draft.freshness ?? null) !== null ||
    (draft.full_sweep ?? null) !== null
  )
}
