// PROTOTYPE (#256), throwaway. What the variants share: the address's parameters, the
// prototype endpoint, and the real rename, remove and add-anyway calls.
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSyncExternalStore } from 'react'
import {
  addRejectedCompanyAnywayMutation,
  evaluateAnywayMutation,
  removeFromWatchlistMutation,
  renameWatchlistEntryMutation,
} from '../api/@tanstack/react-query.gen'
import type { WatchlistEntryRead } from '../api/types.gen'

export const STATS = [
  'active',
  'waiting_screening',
  'screened_out',
  'screened_in',
  'waiting_evaluation',
  'acted_first',
  'evaluation_failed',
  'evaluated',
  'recommended',
  'closed',
] as const
export type Stat = (typeof STATS)[number]
export type Stats = Record<Stat, number>
export type Group = 'matches' | 'none_in' | 'nothing_active' | 'attention' | 'rejected'
export type Entry = WatchlistEntryRead & { group: Group; stats: Stats }
export type Page = {
  items: Entry[]
  total: number
  page: number
  page_size: number
  groups: Partial<Record<Group, Stats & { companies: number }>>
}
export type Posting = {
  id: number
  title: string
  location_text: string | null
  step:
    | 'evaluated'
    | 'evaluation_failed'
    | 'waiting_evaluation'
    | 'triaged_first'
    | 'applied_first'
    | 'waiting_screening'
    | 'screened_out'
  recommendation: 'apply' | 'maybe' | 'skip' | null
  closed_at: string | null
  failed: { question: 'title' | 'location' | 'focus'; score: number; needs: number }[]
}
/** The parts a company's pulled postings fall into: every one is in exactly one. */
export type Show = 'screened_in' | 'screened_out' | 'waiting_screening' | 'closed'
export type PostingPage = { items: Posting[]; counts: Record<Show, number>; total: number; page: number; page_size: number }

export const GROUPS: { group: Group; label: string }[] = [
  { group: 'matches', label: 'With matches' },
  { group: 'none_in', label: 'None screened in' },
  { group: 'nothing_active', label: 'Nothing active' },
  { group: 'attention', label: 'Needs attention' },
  { group: 'rejected', label: 'Rejected by discovery' },
]

/** The definitions, as the user would read them. */
export const DEFINITIONS: { label: string; text: string }[] = [
  { label: 'Active', text: 'Postings still on the board. Every other number counts only these, except Closed.' },
  { label: 'Waiting for Screening', text: 'Not screened yet on their current text and Screening Rules.' },
  { label: 'Screened out', text: 'Screened, and did not meet the Screening Rules.' },
  { label: 'Screened in', text: 'Met the Screening Rules, or you chose to evaluate them anyway.' },
  { label: 'Waiting for Evaluation', text: 'Screened in, with the Evaluation still to come.' },
  {
    label: 'You acted on first',
    text: 'Screened in, but you triaged it or started an Application before its Evaluation, so it gets none unless you ask for one.',
  },
  { label: 'Failed', text: 'Screened in, but the Evaluation failed. It is not tried again by itself.' },
  { label: 'Evaluated', text: 'Screened in, with a finished Evaluation.' },
  { label: 'Apply or maybe', text: 'Evaluated, and the recommendation is to apply, or maybe.' },
  { label: 'Closed', text: 'Postings no longer on the board.' },
]

// The search part of the address: the variant, the search and the page survive a reload

const listeners = new Set<() => void>()
window.addEventListener('popstate', () => listeners.forEach((each) => each()))

export function setParams(changes: Record<string, string | null>) {
  const url = new URL(window.location.href)
  for (const [name, value] of Object.entries(changes)) {
    if (value === null || value === '') url.searchParams.delete(name)
    else url.searchParams.set(name, value)
  }
  window.history.replaceState(null, '', url)
  listeners.forEach((each) => each())
}

export function useParam(name: string): string | null {
  return useSyncExternalStore(
    (changed) => {
      listeners.add(changed)
      return () => listeners.delete(changed)
    },
    () => new URLSearchParams(window.location.search).get(name),
  )
}

export async function get<T>(path: string, params: Record<string, string | number | boolean | null>): Promise<T> {
  const query = new URLSearchParams()
  for (const [name, value] of Object.entries(params)) {
    if (value !== null && value !== '') query.set(name, String(value))
  }
  const response = await fetch(`/api/prototype/watchlist${path}?${query}`)
  if (!response.ok) throw new Error(`${response.status}`)
  return response.json() as Promise<T>
}

export type Asked = {
  q: string
  group?: Group | null
  sort: string
  desc: boolean
  page: number
  page_size: number
}

export function usePage(asked: Asked) {
  const rare = useParam('data') === 'rare'
  const params = { ...asked, group: asked.group ?? null, rare }
  return useQuery({
    queryKey: ['prototype-watchlist', 'page', params],
    queryFn: () => get<Page>('', params),
    placeholderData: keepPreviousData,
  })
}

/** A company's postings in one part whose title contains `q`, 50 at a time. */
export function usePostings(entryId: number, show: Show, q: string) {
  const rare = useParam('data') === 'rare'
  return useInfiniteQuery({
    queryKey: ['prototype-watchlist', 'postings', entryId, show, rare, q],
    queryFn: ({ pageParam }) =>
      get<PostingPage>(`/${entryId}/postings`, { show, rare, q, page: pageParam, page_size: 50 }),
    initialPageParam: 1,
    getNextPageParam: (page) => (page.page * page.page_size < page.total ? page.page + 1 : null),
    // The list stays while the next search loads, but not while another part or company does
    placeholderData: (last, query) =>
      query?.queryKey[2] === entryId && query.queryKey[3] === show ? last : undefined,
  })
}

/** Sends a screened-out posting on to its Evaluation. */
export function useEvaluateAnyway(onSent: () => void) {
  const refresh = useRefresh()
  return useMutation({
    ...evaluateAnywayMutation(),
    onSuccess: () => {
      onSent()
      return refresh()
    },
  })
}

export function useRefresh() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: ['prototype-watchlist'] })
}

/** `onGone` runs when the entry is about to leave the list, before the list is fetched again. */
export function useEntryActions(onGone?: () => void) {
  const onSuccess = useRefresh()
  const leavesOnAdd = useParam('group') === 'rejected'
  const gone = () => {
    onGone?.()
    return onSuccess()
  }
  return {
    rename: useMutation({ ...renameWatchlistEntryMutation(), onSuccess }),
    remove: useMutation({ ...removeFromWatchlistMutation(), onSuccess: gone }),
    addAnyway: useMutation({ ...addRejectedCompanyAnywayMutation(), onSuccess: leavesOnAdd ? gone : onSuccess }),
  }
}
