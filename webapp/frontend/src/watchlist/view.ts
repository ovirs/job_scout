import { useEffect, useState } from 'react'
import type { CompanyPostingsPageRead, ListCompanyPostingsData, ListWatchlistData, WatchlistCompanyRead } from '../api/types.gen'
import { WAITING_REFRESH_MS } from '../WaitBanner'

type ListQuery = NonNullable<ListWatchlistData['query']>
export type Filter = NonNullable<ListQuery['filter']>
export type Sort = NonNullable<ListQuery['sort']>
export type Order = NonNullable<ListQuery['order']>
export type PostingTab = NonNullable<NonNullable<ListCompanyPostingsData['query']>['tab']>

export const FILTERS: { filter: Filter; label: string }[] = [
  { filter: 'with_matches', label: 'With matches' },
  { filter: 'none_screened_in', label: 'None screened in' },
  { filter: 'nothing_active', label: 'Nothing active' },
  { filter: 'needs_attention', label: 'Needs attention' },
  { filter: 'rejected', label: 'Rejected by discovery' },
]

export const COLUMNS: { sort: Sort; label: string }[] = [
  { sort: 'name', label: 'Company' },
  { sort: 'active', label: 'Active' },
  { sort: 'screened_in', label: 'Screened in' },
  { sort: 'recommended', label: 'Apply or maybe' },
]

export const PAGE_SIZES = [25, 50, 100]

export const TABS: { tab: PostingTab; label: string; empty: string }[] = [
  { tab: 'screened_in', label: 'Screened in', empty: 'None of its postings screened in.' },
  { tab: 'screened_out', label: 'Screened out', empty: 'None of its postings screened out.' },
  { tab: 'waiting_for_screening', label: 'Waiting for Screening', empty: 'None waiting.' },
  { tab: 'closed', label: 'Closed', empty: 'None closed.' },
]

/** What the page shows. It is kept in the address, after `#/watchlist?`, so that going back to
 * it, or reloading, shows the same. */
export type View = {
  q: string
  filter: Filter | null
  sort: Sort
  order: Order
  page: number
  size: number
  /** The company the user picked, or acted in; null while the first is open by itself. On a
   * phone it shows in place of the list. */
  company: number | null
  /** That company's posting tab, and the titles searched for in it. */
  tab: PostingTab
  find: string
}

/** How a company opens. */
export const FRESH_COMPANY = { tab: 'screened_in', find: '' } satisfies Partial<View>

const ADDRESS = '#/watchlist'

export function firstOrder(sort: Sort): Order {
  return sort === 'name' ? 'asc' : 'desc'
}

function viewAt(hash: string): View {
  const params = new URLSearchParams(hash.split('?')[1])
  const one = <T,>(name: string, allowed: T[]) => allowed.find((each) => String(each) === params.get(name))
  const id = (name: string) => {
    const number = Number(params.get(name))
    return Number.isSafeInteger(number) && number > 0 ? number : null
  }
  const sort = one('sort', COLUMNS.map((each) => each.sort)) ?? 'screened_in'
  return {
    q: params.get('q') ?? '',
    filter: one('filter', FILTERS.map((each) => each.filter)) ?? null,
    sort,
    order: one<Order>('order', ['asc', 'desc']) ?? firstOrder(sort),
    page: id('page') ?? 1,
    size: one('size', PAGE_SIZES) ?? PAGE_SIZES[0]!,
    company: id('company'),
    tab: one('tab', TABS.map((each) => each.tab)) ?? FRESH_COMPANY.tab,
    find: params.get('find') ?? '',
  }
}

function addressOf(view: View): string {
  const usual: Record<keyof View, string | number | null> = {
    q: '',
    filter: null,
    sort: 'screened_in',
    order: firstOrder(view.sort),
    page: 1,
    size: PAGE_SIZES[0]!,
    company: null,
    ...FRESH_COMPANY,
  }
  const params = new URLSearchParams()
  for (const name of Object.keys(usual) as (keyof View)[]) {
    if (view[name] !== usual[name]) params.set(name, String(view[name]))
  }
  return params.size > 0 ? `${ADDRESS}?${params}` : ADDRESS
}

/** Where the page was scrolled to as the user left it for one of the company's postings. */
export type Scroll = {
  company: number
  posting: number
  /** How far down the posting was from the top of what the company scrolls in: what is above
   * it may be of another height on the way back. */
  offset: number
  pane: number
  page: number
  /** How many of the postings the list asked for. */
  wanted: number
  /** Whether "What the numbers mean" was open. */
  explained: boolean
}

/** The view, and how to change it. A change never adds a step to go back over. */
export function useView(): [View, (changes: Partial<View>, leftAt?: Scroll) => void] {
  const [view, setView] = useState(() => viewAt(window.location.hash))
  function change(changes: Partial<View>, leftAt?: Scroll) {
    // An answer may come after the user left the page, whose address is another's then
    if (window.location.hash.split('?')[0] !== ADDRESS) return
    const next = { ...viewAt(window.location.hash), ...changes }
    window.history.replaceState(leftAt ? { leftAt } : null, '', addressOf(next))
    setView(next)
  }
  return [view, change]
}

/** Where the user left this page from, when they are back on it. */
export function leftAt(): Scroll | null {
  const state = window.history.state as { leftAt?: Scroll } | null
  return state?.leftAt ?? null
}

/** Counts the times the address was changed other than by the page itself, such as by the link
 * to it in the navigation: the page then starts over from the address. */
export function useArrivals(): number {
  const [arrivals, setArrivals] = useState(0)
  useEffect(() => {
    const arrive = () => setArrivals((count) => count + 1)
    window.addEventListener('hashchange', arrive)
    return () => window.removeEventListener('hashchange', arrive)
  }, [])
  return arrivals
}

/** How soon to look again: often while an Evaluation is queued or running, and more slowly
 * while one waits, as the Job Postings lists do. */
export function refreshAfter(
  found: Pick<WatchlistCompanyRead | CompanyPostingsPageRead, 'evaluating' | 'evaluation_waiting'>[],
): number | false {
  if (found.some((each) => each.evaluating)) return 1000
  return found.some((each) => each.evaluation_waiting) ? WAITING_REFRESH_MS : false
}

export const count = (n: number) => n.toLocaleString()
export const companies = (n: number) => `${count(n)} ${n === 1 ? 'company' : 'companies'}`
