// PROTOTYPE (#214), throwaway. Four structures for Settings, switchable via `?variant=`, on the
// existing `#/settings` route, next to the page as it is now.
//
// Everything is in memory: GETs are answered from made-up data, and nothing is ever
// sent to a backend. A reload starts over.
import type { QueryClient } from '@tanstack/react-query'
import { useSyncExternalStore } from 'react'
import type {
  AtsFrequencyRead,
  DefaultRead,
  FirstRunBudgetRead,
  Frequency,
  LlmUsageRead,
  ModelPricesRead,
  ModelsRead,
  Provider,
  ProviderRead,
  ScreeningRead,
  ScreeningRulesRead,
  SearchProviderRead,
  SearchRequestsRead,
  WaitRead,
} from '../api/types.gen'
import sample from './sample.json'

export type Data = {
  '/api/settings/providers': ProviderRead[]
  '/api/settings/models': ModelsRead
  '/api/settings/defaults': DefaultRead[]
  '/api/settings/model-prices': ModelPricesRead
  '/api/settings/search-providers': SearchProviderRead[]
  '/api/search-providers/usage': SearchRequestsRead[]
  '/api/settings/atss': AtsFrequencyRead[]
  '/api/settings/discovery': { limit_companies_per_run: number | null }
  '/api/screening': ScreeningRead
  '/api/settings/llm-usage': LlmUsageRead
  '/api/settings/first-run-budget': FirstRunBudgetRead
  '/api/screening-rules': ScreeningRulesRead
  '/api/waits': WaitRead[]
}

export type Scenario = 'quiet' | 'busy'

const params = new URLSearchParams(window.location.search)
export const scenario: Scenario = params.get('data') === 'busy' ? 'busy' : 'quiet'

/** A made-up month in which everything is set up and some limits are reached. */
function busy(d: Data) {
  const key = { masked: '••••demo', saved_at: '2026-12-01T09:00:00Z' }
  const [anthropic, openai, google] = d['/api/settings/providers'] as [ProviderRead, ProviderRead, ProviderRead]
  anthropic.toward_cap = { calls: 412, cost: 25.08, unknown_cost_calls: 0 }
  anthropic.cap_resumes_on = '2027-01-01'
  openai.key = null
  google.toward_cap = { calls: 9120, cost: 1.94, unknown_cost_calls: 0 }
  for (const p of d['/api/settings/models'].providers) p.refused = null
  d['/api/settings/models'].providers = d['/api/settings/models'].providers.filter((p) => p.provider !== 'openai')
  const used = { serper: 1996, brave: 312 }
  for (const s of d['/api/settings/search-providers']) s.key = key
  for (const u of d['/api/search-providers/usage']) {
    u.requests = used[u.search_provider]
    u.left = (u.monthly_cap ?? 0) - u.requests
    u.stopped = u.left < u.run_pages
  }
  d['/api/settings/first-run-budget'].spent = { calls: 690, cost: 48.2, unknown_cost_calls: 0 }
  const rows = d['/api/settings/llm-usage'].tokens
  const cost = { evaluation: 21.4, extraction: 3.31, location_search_words: 0.01, screening: 1.71, cover_letter: 0.36, board_check: 0.23 }
  const calls = { evaluation: 268, extraction: 130, location_search_words: 4, screening: 8410, cover_letter: 10, board_check: 710 }
  for (const step of ['cover_letter', 'board_check'] as const) {
    const like = rows.find((r) => r.step === (step === 'cover_letter' ? 'evaluation' : 'screening'))
    if (like && !rows.some((r) => r.step === step)) rows.push({ ...like, step })
  }
  for (const r of rows) {
    r.cost = cost[r.step]
    r.calls = calls[r.step]
  }
  d['/api/waits'] = [
    { id: 1, reason: 'monthly_cap', provider: 'anthropic', model: null, detail: null, since: '2026-12-22T08:00:00Z', next_try_at: null, resumes_on: '2027-01-01', waiting_postings: 14 },
  ]
  return d
}

let data = structuredClone(sample) as unknown as Data
if (scenario === 'busy') data = busy(data)

const listeners = new Set<() => void>()
let client: QueryClient | null = null

export function useData(): Data {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => data,
  )
}

/** Saves a change in memory, and says so. */
export function change(what: string, edit: (draft: Data) => void) {
  const next = structuredClone(data)
  edit(next)
  // What the backend would work out again
  for (const u of next['/api/search-providers/usage']) {
    const s = next['/api/settings/search-providers'].find((each) => each.search_provider === u.search_provider)
    if (!s) continue
    u.monthly_cap = s.monthly_cap
    u.run_pages = s.pages
    u.left = s.monthly_cap === null ? null : Math.max(0, s.monthly_cap - u.requests)
    u.stopped = u.left !== null && u.left < u.run_pages
  }
  for (const p of next['/api/settings/providers']) {
    p.cap_resumes_on = p.monthly_cap !== null && (p.toward_cap.cost ?? 0) >= p.monthly_cap ? '2027-01-01' : null
  }
  next['/api/waits'] = next['/api/waits'].filter(
    (w) => w.reason !== 'monthly_cap' || next['/api/settings/providers'].some((p) => p.provider === w.provider && p.cap_resumes_on),
  )
  const google = next['/api/settings/providers'].find((p) => p.provider === 'google')
  next['/api/screening'].has_google_key = Boolean(google?.key)
  data = next
  for (const listener of listeners) listener()
  void client?.invalidateQueries()
  toast(`${what} · saved in memory only`)
}

export function toast(text: string) {
  document.querySelector('.proto-toast')?.remove()
  const el = document.createElement('div')
  el.className = 'proto-toast'
  el.setAttribute('role', 'status')
  el.textContent = text
  document.body.append(el)
  setTimeout(() => el.remove(), 2600)
}

/** Answers every /api request from memory. The app's own pages read through it; their writes
 * are refused, and only the prototype's own controls save. */
export function installFakeApi(queryClient: QueryClient) {
  client = queryClient
  const real = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    const request = new Request(input, init)
    const path = new URL(request.url).pathname
    if (!path.startsWith('/api/')) return real(input, init)
    const json = (body: unknown, status = 200) => Response.json(body, { status })
    if (path === '/api/settings/search-providers/estimate') return json(estimate(data))
    if (request.method !== 'GET') {
      toast('Not saved: this page is read-only in the prototype')
      return json({ detail: 'Read-only in the prototype.' }, 409)
    }
    const lists = ['/api/job-postings', '/api/applications', '/api/watchlist', '/api/leads', '/api/deal-breakers']
    const answer = (data as Record<string, unknown>)[path]
    if (answer !== undefined) return json(answer)
    if (lists.includes(path)) return json([])
    return json({ detail: 'Not in the prototype.' }, 404)
  }
}

// --- What the variants work out from the data ------------------------------------------------

export const PER_MONTH: Record<Frequency, number> = { off: 0, weekly: 4.3, every_3_days: 10, daily: 30 }

/** Roughly what a month of Discovery makes; the app replays the schedule, this multiplies. */
export function estimate(d: Data, assumeKeys = false) {
  const rules = d['/api/screening-rules']
  const words = rules.acceptable_locations.reduce((n, l) => n + (l.search_words?.length ?? 0), 0)
  return d['/api/settings/search-providers'].map((s) => {
    let runs = 0
    for (const title of rules.target_titles)
      for (const ats of d['/api/settings/atss'])
        runs += words * Math.min(PER_MONTH[title.frequency], PER_MONTH[ats.frequency], PER_MONTH[s.frequency])
    runs = Math.round(runs)
    return {
      search_provider: s.search_provider,
      in_use: (assumeKeys || s.key !== null) && s.frequency !== 'off',
      runs,
      requests: runs * s.pages,
    }
  })
}

export type Area = 'keys' | 'models' | 'discovery' | 'screening' | 'budgets'
export type Problem = {
  id: string
  tone: 'bad' | 'warn'
  area: Area
  /** The company it is about, if any. */
  about?: string
  title: string
  detail: string
}

/** Everything that stops or holds back work now, whichever part of Settings fixes it. */
export function problems(d: Data): Problem[] {
  const found: Problem[] = []
  for (const p of d['/api/settings/models'].providers) {
    if (p.refused)
      found.push({ id: `refused-${p.provider}`, tone: 'bad', area: 'keys', about: p.provider, title: `${p.name} refuses its key`, detail: 'Its API key has expired. Replace it, or remove it if you no longer use it.' })
  }
  if (!d['/api/settings/search-providers'].some((s) => s.key && s.frequency !== 'off'))
    found.push({ id: 'no-search', tone: 'bad', area: 'keys', about: 'serper', title: 'Discovery is not searching', detail: 'No Search Provider has a key. Start with Serper.' })
  if (!d['/api/screening'].has_google_key)
    found.push({ id: 'no-google', tone: 'bad', area: 'keys', about: 'google', title: 'Screening cannot run', detail: 'It needs a Google key.' })
  for (const p of d['/api/settings/providers'])
    if (p.cap_resumes_on)
      found.push({ id: `cap-${p.provider}`, tone: 'warn', area: 'budgets', about: p.provider, title: `${p.name} reached its Monthly Cap`, detail: 'Automatic work on it waits until 1 January, or until you raise the cap.' })
  for (const u of d['/api/search-providers/usage'])
    if (u.stopped)
      found.push({ id: `cap-${u.search_provider}`, tone: 'warn', area: 'budgets', about: u.search_provider, title: `${u.name} reached its Monthly Cap`, detail: 'Its searches wait until 1 January, or until you raise the cap.' })
  const budget = d['/api/settings/first-run-budget']
  if (budget.budget !== null && (budget.spent.cost ?? 0) >= budget.budget)
    found.push({ id: 'first-run', tone: 'warn', area: 'budgets', about: 'first-run', title: 'The First Run Budget is spent', detail: 'First Runs wait until you raise it.' })
  return found
}

export type CatalogModel = {
  provider: Provider
  id: string
  name: string
  efforts: string[]
  hidden: boolean
  usedBy: string[]
  price: ModelPricesRead['prices'][number] | undefined
}

/** The models the Providers list, each with its price and the steps that run on it. */
export function catalog(d: Data): CatalogModel[] {
  const prices = d['/api/settings/model-prices'].prices
  return d['/api/settings/models'].providers.flatMap((p) =>
    p.models
      .filter((m) => d['/api/settings/models'].show_snapshots || !m.snapshot)
      .map((m) => ({
        provider: m.provider,
        id: m.id,
        name: m.display_name,
        efforts: m.efforts,
        hidden: m.hidden,
        usedBy: d['/api/settings/defaults']
          .filter((s) => s.choice?.provider === m.provider && s.choice.model === m.id)
          .map((s) => s.name),
        price: prices.find((each) => each.provider === m.provider && each.model === m.id),
      })),
  )
}

export function spentOn(d: Data, steps: string[]): { cost: number; calls: number } {
  const rows = d['/api/settings/llm-usage'].tokens.filter((r) => steps.includes(r.step))
  return { cost: rows.reduce((n, r) => n + (r.cost ?? 0), 0), calls: rows.reduce((n, r) => n + r.calls, 0) }
}
