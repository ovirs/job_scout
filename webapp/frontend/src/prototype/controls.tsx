// PROTOTYPE (#214), throwaway. The leaf controls the variants place; each variant decides the
// layout around them.
import { type FormEvent, type ReactNode, useState } from 'react'
import type { Frequency, ModelChoiceBody, Provider, SearchProvider, SearchProviderRead } from '../api/types.gen'
import { age } from '../age'
import { Badge } from '../Badge'
import { FREQUENCY_NAMES } from '../FrequencyPicker'
import { PROVIDER_NAMES } from '../ModelChoiceFields'
import { STEP_NAMES } from '../steps'
import { type CatalogModel, type Data, type Problem, catalog, change, estimate, problems, useData } from './store'

export const usd = (value: number | null) =>
  value === null ? 'unknown' : value > 0 && value < 0.01 ? '<$0.01' : `$${value.toFixed(2)}`

export function Help({ children, label = 'How this works' }: { children: ReactNode; label?: string }) {
  return (
    <details className="p-help">
      <summary>{label}</summary>
      <div>{children}</div>
    </details>
  )
}

export function Meter({ used, cap }: { used: number; cap: number | null }) {
  const share = cap ? Math.min(1, used / cap) : 0
  const tone = cap === null ? '' : share >= 0.995 ? 'bad' : share >= 0.8 ? 'warn' : ''
  return (
    <div className="p-meter" role="img" aria-label={cap === null ? 'No limit' : `${Math.round(share * 100)}% used`}>
      <span className={tone} style={{ width: `${share * 100}%` }} />
    </div>
  )
}

/** A select that saves as soon as it changes. */
export function Pick<T extends string>(props: {
  label: string
  hideLabel?: boolean
  value: T
  names: Record<T, string>
  onPick: (value: T) => void
}) {
  return (
    <label className="p-pick">
      <span className={props.hideLabel ? 'visually-hidden' : undefined}>{props.label}</span>
      <select value={props.value} onChange={(e) => props.onPick(e.target.value as T)}>
        {(Object.keys(props.names) as T[]).map((each) => (
          <option key={each} value={each}>
            {props.names[each]}
          </option>
        ))}
      </select>
    </label>
  )
}

export function ProblemNote({ problem, action }: { problem: Problem; action?: ReactNode }) {
  return (
    <div className={`p-problem ${problem.tone}`} role="status">
      <div>
        <strong>{problem.title}.</strong> {problem.detail}
      </div>
      {action}
    </div>
  )
}

// --- Keys --------------------------------------------------------------------------------------

export type Company = { id: Provider | SearchProvider; name: string; kind: 'llm' | 'search'; key: { masked: string; saved_at: string } | null; use: string }

export function companies(d: Data): Company[] {
  const uses: Record<string, string> = {
    anthropic: 'Claude models',
    openai: 'GPT models',
    google: 'Gemini models, and all Screening',
    serper: 'Google results. Start with this one',
    brave: 'Its own index. Finds some companies Serper misses',
  }
  return [
    ...d['/api/settings/providers'].map((p) => ({ id: p.provider, name: p.name, kind: 'llm' as const, key: p.key, use: uses[p.provider] ?? '' })),
    ...d['/api/settings/search-providers'].map((p) => ({ id: p.search_provider, name: p.name, kind: 'search' as const, key: p.key, use: uses[p.search_provider] ?? '' })),
  ]
}

function setKey(company: Company, key: Company['key']) {
  change(key ? `${company.name} key` : `${company.name} key removed`, (d) => {
    const p = d['/api/settings/providers'].find((each) => each.provider === company.id)
    if (p) p.key = key as typeof p.key
    const s = d['/api/settings/search-providers'].find((each) => each.search_provider === company.id)
    if (s) s.key = key as typeof s.key
    const listed = d['/api/settings/models'].providers.find((each) => each.provider === company.id)
    if (listed) listed.refused = null
  })
}

export function KeyControl({ company }: { company: Company }) {
  const refused = problems(useData()).some((p) => p.id === `refused-${company.id}`)
  const [open, setOpen] = useState(false)
  const [typed, setTyped] = useState('')
  function submit(event: FormEvent) {
    event.preventDefault()
    setKey(company, { masked: '••••demo', saved_at: new Date().toISOString() })
    setOpen(false)
    setTyped('')
  }
  if (open)
    return (
      <form className="p-inline" onSubmit={submit}>
        <input aria-label={`${company.name} API key`} placeholder="Any text: it is not sent" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <button type="submit" disabled={!typed.trim()}>
          Save key
        </button>
        <button type="button" onClick={() => setOpen(false)}>
          Cancel
        </button>
      </form>
    )
  return (
    <div className="p-inline">
      {company.key ? (
        <>
          <code>{company.key.masked}</code>
          {refused ? <Badge tone="bad">Expired</Badge> : <span className="hint">saved {age(company.key.saved_at)}</span>}
          <button type="button" onClick={() => setOpen(true)}>
            Replace
          </button>
          <button type="button" className="p-quiet" onClick={() => setKey(company, null)}>
            Remove
          </button>
        </>
      ) : (
        <button type="button" onClick={() => setOpen(true)}>
          Add key
        </button>
      )}
    </div>
  )
}

// --- Limits ------------------------------------------------------------------------------------

export type Limit = { id: string; name: string; unit: 'usd' | 'requests' | 'companies'; per: string; value: number | null; used: number | null; note: string; save: (value: number | null) => void }

export function limits(d: Data): Limit[] {
  const budget = d['/api/settings/first-run-budget']
  return [
    ...d['/api/settings/providers'].map((p): Limit => ({
      id: p.provider, name: p.name, unit: 'usd', per: 'a month', value: p.monthly_cap, used: p.toward_cap.cost ?? 0, note: `${p.toward_cap.calls.toLocaleString()} calls`,
      save: (value) => change(`${p.name} Monthly Cap`, (x) => { const e = x['/api/settings/providers'].find((i) => i.provider === p.provider); if (e) e.monthly_cap = value }),
    })),
    ...d['/api/settings/search-providers'].map((s): Limit => ({
      id: s.search_provider, name: s.name, unit: 'requests', per: 'a month', value: s.monthly_cap, used: d['/api/search-providers/usage'].find((u) => u.search_provider === s.search_provider)?.requests ?? 0, note: '',
      save: (value) => change(`${s.name} Monthly Cap`, (x) => { const e = x['/api/settings/search-providers'].find((i) => i.search_provider === s.search_provider); if (e) e.monthly_cap = value }),
    })),
    {
      id: 'first-run', name: 'First Run Budget', unit: 'usd', per: 'once, for all First Runs', value: budget.budget, used: budget.spent.cost ?? 0, note: `${budget.spent.calls.toLocaleString()} calls`,
      save: (value) => change('First Run Budget', (x) => { x['/api/settings/first-run-budget'].budget = value }),
    },
  ]
}

export function amount(limit: Limit, value: number | null) {
  if (value === null) return 'No limit'
  return limit.unit === 'usd' ? usd(value) : value.toLocaleString()
}

export function companyLimit(d: Data): Limit {
  return {
    id: 'companies', name: 'New companies', unit: 'companies', per: 'a day', value: d['/api/settings/discovery'].limit_companies_per_run, used: null, note: '',
    save: (value) => change('Companies a day', (x) => { x['/api/settings/discovery'].limit_companies_per_run = value }),
  }
}

export function LimitControl({ limit }: { limit: Limit }) {
  const [typed, setTyped] = useState<string | null>(null)
  const shown = typed ?? String(limit.value ?? '')
  const number = Number(shown)
  const changed = typed !== null && number !== limit.value
  return (
    <form
      className="p-inline"
      onSubmit={(e) => {
        e.preventDefault()
        limit.save(number)
        setTyped(null)
      }}
    >
      {limit.value === null && typed === null ? (
        <>
          <span className="missing">No limit</span>
          <button type="button" onClick={() => setTyped('25')}>
            Set one
          </button>
        </>
      ) : (
        <>
          {limit.unit === 'usd' && <span aria-hidden="true">$</span>}
          <input className="p-number" type="number" min={1} step="any" aria-label={`${limit.name} limit, ${limit.unit === 'usd' ? 'dollars' : limit.unit} ${limit.per}`} value={shown} onChange={(e) => setTyped(e.target.value)} />
          <span className="hint">{limit.unit === 'usd' ? limit.per : `${limit.unit} ${limit.per}`}</span>
          {changed ? (
            <>
              <button type="submit" disabled={!(number > 0)}>
                Save
              </button>
              <button type="button" onClick={() => setTyped(null)}>
                Discard
              </button>
            </>
          ) : (
            limit.value !== null && (
              <button type="button" className="p-quiet" onClick={() => limit.save(null)}>
                Turn off
              </button>
            )
          )}
        </>
      )}
    </form>
  )
}

// --- Models ------------------------------------------------------------------------------------

/** The step's default model and effort, saved as soon as either changes. */
export function StepModel({ step }: { step: string }) {
  const d = useData()
  const entry = d['/api/settings/defaults'].find((each) => each.step === step)
  const offered = catalog(d).filter((m) => !m.hidden)
  if (!entry) return null
  const model = offered.find((m) => m.provider === entry.choice?.provider && m.id === entry.choice.model)
  const save = (choice: ModelChoiceBody) =>
    change(entry.name, (x) => {
      const e = x['/api/settings/defaults'].find((each) => each.step === step)
      if (e) e.choice = choice
    })
  const rec = entry.recommended
  const onRec = rec && entry.choice && rec.provider === entry.choice.provider && rec.model === entry.choice.model && rec.effort === entry.choice.effort
  return (
    <div className="p-inline">
      <select
        aria-label={`Model for ${entry.name}`}
        value={entry.choice ? `${entry.choice.provider}/${entry.choice.model}` : ''}
        onChange={(e) => {
          const next = offered.find((m) => `${m.provider}/${m.id}` === e.target.value)
          if (next) save({ provider: next.provider, model: next.id, effort: null })
        }}
      >
        {[...new Set(offered.map((m) => m.provider))].map((p) => (
          <optgroup key={p} label={PROVIDER_NAMES[p]}>
            {offered.filter((m) => m.provider === p).map((m) => (
              <option key={m.id} value={`${p}/${m.id}`}>
                {m.name}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      {entry.choice && model && model.efforts.length > 0 && (
        <select aria-label={`Effort for ${entry.name}`} value={entry.choice.effort ?? ''} onChange={(e) => entry.choice && save({ ...entry.choice, effort: e.target.value || null })}>
          <option value="">Default effort</option>
          {model.efforts.map((e) => (
            <option key={e} value={e}>
              {e} effort
            </option>
          ))}
        </select>
      )}
      {onRec && <Badge tone="accent">Recommended</Badge>}
      {rec && !onRec && (
        <button type="button" className="p-quiet" onClick={() => save(rec)}>
          Use recommended: {offered.find((m) => m.id === rec.model)?.name ?? rec.model}
          {rec.effort && `, ${rec.effort}`}
        </button>
      )}
    </div>
  )
}

export function stepChoice(d: Data, step: string): string {
  const choice = d['/api/settings/defaults'].find((each) => each.step === step)?.choice
  if (!choice) return 'None chosen'
  const name = catalog(d).find((m) => m.provider === choice.provider && m.id === choice.model)?.name ?? choice.model
  return `${name}${choice.effort ? `, ${choice.effort}` : ''}`
}

/** Models and their prices in one table: what is offered, what it costs, what runs on it. */
export function ModelCatalog({ provider }: { provider?: Provider }) {
  const d = useData()
  const [show, setShow] = useState<'offered' | 'unpriced' | 'all'>('offered')
  const [find, setFind] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const all = catalog(d).filter((m) => !provider || m.provider === provider)
  const tests = { offered: (m: CatalogModel) => !m.hidden, unpriced: (m: CatalogModel) => !m.hidden && !m.price?.price, all: () => true }
  const names = { offered: 'Offered', unpriced: 'No price', all: 'All' }
  const rows = all.filter(tests[show]).filter((m) => `${m.name} ${m.id}`.toLowerCase().includes(find.toLowerCase()))
  const hide = (m: CatalogModel) =>
    change(m.hidden ? `${m.name} offered` : `${m.name} hidden`, (x) => {
      for (const p of x['/api/settings/models'].providers) for (const each of p.models) if (each.provider === m.provider && each.id === m.id) each.hidden = !m.hidden
    })
  return (
    <>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label="Which models">
          {(Object.keys(names) as (keyof typeof names)[]).map((each) => (
            <button key={each} type="button" aria-pressed={show === each} onClick={() => setShow(each)}>
              {names[each]} {all.filter(tests[each]).length}
            </button>
          ))}
        </div>
        <input type="search" aria-label="Find a model" placeholder="Find a model" value={find} onChange={(e) => setFind(e.target.value)} />
      </div>
      <table className="p-table" aria-label="Models">
        <thead>
          <tr>
            <th>Model</th>
            <th className="num">Input $/M</th>
            <th className="num">Output $/M</th>
            <th>Runs</th>
            <th>
              <span className="visually-hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((m) => (
            <tr key={`${m.provider}/${m.id}`} className={m.hidden ? 'p-off' : undefined}>
              <td>
                <strong>{m.name}</strong> {!provider && <span className="hint">{PROVIDER_NAMES[m.provider]}</span>}
              </td>
              {editing === m.id ? (
                <PriceCells model={m} onDone={() => setEditing(null)} />
              ) : (
                <>
                  {m.price?.price ? (
                    <>
                      <td className="num">{m.price.price.input.toFixed(2)}</td>
                      <td className="num">{m.price.price.output.toFixed(2)}</td>
                    </>
                  ) : (
                    <td className="num" colSpan={2}>
                      <Badge tone="warn">No price</Badge>
                    </td>
                  )}
                  <td>{m.usedBy.length > 0 ? m.usedBy.map((s) => <Badge key={s} tone="accent">{s}</Badge>) : null}</td>
                  <td>
                    <div className="p-inline end">
                      <button type="button" className="p-quiet" onClick={() => setEditing(m.id)}>
                        {m.price?.price ? 'Price' : 'Add price'}
                      </button>
                      <button type="button" className="p-quiet" onClick={() => hide(m)}>
                        {m.hidden ? 'Offer' : 'Hide'}
                      </button>
                    </div>
                  </td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p className="hint">No models here.</p>}
    </>
  )
}

function PriceCells({ model, onDone }: { model: CatalogModel; onDone: () => void }) {
  const [input, setInput] = useState(String(model.price?.price?.input ?? ''))
  const [output, setOutput] = useState(String(model.price?.price?.output ?? ''))
  const ok = input !== '' && output !== ''
  function save() {
    change(`${model.name} price`, (x) => {
      const prices = x['/api/settings/model-prices'].prices
      const price = { input: Number(input), output: Number(output), cache_read: model.price?.price?.cache_read ?? Number(input), cache_write: model.price?.price?.cache_write ?? Number(input) }
      const found = prices.find((p) => p.provider === model.provider && p.model === model.id)
      if (found) Object.assign(found, { price, own: true })
      else prices.push({ provider: model.provider, model: model.id, price, own: true, reset_to: null, next: null })
    })
    onDone()
  }
  return (
    <>
      <td className="num">
        <input className="p-number" type="number" aria-label="Input price" value={input} onChange={(e) => setInput(e.target.value)} />
      </td>
      <td className="num">
        <input className="p-number" type="number" aria-label="Output price" value={output} onChange={(e) => setOutput(e.target.value)} />
      </td>
      <td className="hint">Cache prices left out of the prototype</td>
      <td>
        <div className="p-inline end">
          <button type="button" disabled={!ok} onClick={save}>
            Save
          </button>
          <button type="button" className="p-quiet" onClick={onDone}>
            Cancel
          </button>
        </div>
      </td>
    </>
  )
}

// --- Discovery ---------------------------------------------------------------------------------

const PAGES = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [String(i + 1), `${i + 1} ${i ? 'pages' : 'page'}`]))
export const FRESH = { past_day: 'Past day', past_week: 'Past week', past_month: 'Past month', none: 'Any time' }
export const SWEEPS = { off: 'First run only', every_8_weeks: 'Every 8 weeks', every_4_weeks: 'Every 4 weeks', every_2_weeks: 'Every 2 weeks', every_week: 'Every week' }

export function SearchField({ id, field, hideLabel }: { id: SearchProvider; field: 'frequency' | 'pages' | 'freshness' | 'full_sweep'; hideLabel?: boolean }) {
  const d = useData()
  const s = d['/api/settings/search-providers'].find((each) => each.search_provider === id)
  if (!s) return null
  const edit = (what: string, fn: (e: SearchProviderRead) => void) =>
    change(`${s.name}: ${what}`, (x) => {
      const e = x['/api/settings/search-providers'].find((each) => each.search_provider === id)
      if (e) fn(e)
    })
  const named = (label: string) => (hideLabel ? `${label}, ${s.name}` : label)
  if (field === 'frequency') return <Pick hideLabel={hideLabel} label={named('Search')} names={FREQUENCY_NAMES} value={s.frequency} onPick={(v) => edit('how often', (e) => { e.frequency = v })} />
  if (field === 'pages') return <Pick hideLabel={hideLabel} label={named('Read per run')} names={PAGES} value={String(s.pages)} onPick={(v) => edit('pages', (e) => { e.pages = Number(v) })} />
  if (!s.fresh_runs) return <span className="hint">Always a Full Sweep</span>
  if (field === 'freshness') return <Pick hideLabel={hideLabel} label={named('Fresh Runs ask for')} names={FRESH} value={s.fresh_runs.freshness} onPick={(v) => edit('Fresh Runs', (e) => { if (e.fresh_runs) e.fresh_runs.freshness = v })} />
  return <Pick hideLabel={hideLabel} label={named('Full Sweeps')} names={SWEEPS} value={s.fresh_runs.full_sweep} onPick={(v) => edit('Full Sweeps', (e) => { if (e.fresh_runs) e.fresh_runs.full_sweep = v })} />
}

/** Both Search Providers side by side: a row for each setting. */
export function SearchProviderTable() {
  const d = useData()
  const all = d['/api/settings/search-providers']
  const rows = [
    ['How often', 'frequency'],
    ['Pages a run reads', 'pages'],
    ['Fresh Runs ask for', 'freshness'],
    ['Full Sweeps', 'full_sweep'],
  ] as const
  return (
    <table className="p-table" aria-label="Search Providers">
      <thead>
        <tr>
          <th />
          {all.map((s) => (
            <th key={s.search_provider}>
              {s.name} {!s.key && <Badge tone="warn">No key</Badge>}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, field]) => (
          <tr key={field}>
            <th scope="row">{label}</th>
            {all.map((s) => (
              <td key={s.search_provider}>
                <SearchField id={s.search_provider} field={field} hideLabel />
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export function setAts(name: string, label: string, frequency: Frequency) {
  change(label, (x) => {
    const e = x['/api/settings/atss'].find((each) => each.name === name)
    if (e) e.frequency = frequency
  })
}

export function AtsGrid() {
  const atss = useData()['/api/settings/atss']
  return (
    <div className="p-ats">
      {atss.map((a) => (
        <div key={a.name}>
          <span>
            <strong>{a.label}</strong>
            <span className="hint">{a.supported ? 'Adds to Watchlist' : 'Leads only'}</span>
          </span>
          <Pick hideLabel label={`Search ${a.label}`} names={FREQUENCY_NAMES} value={a.frequency} onPick={(v) => setAts(a.name, a.label, v)} />
        </div>
      ))}
    </div>
  )
}

/** What a month of searches takes of each Monthly Cap. */
export function EstimateBars() {
  const d = useData()
  return (
    <div className="p-estimate" aria-label="A month of searches">
      {estimate(d, true).map((e) => {
        const s = d['/api/settings/search-providers'].find((each) => each.search_provider === e.search_provider)
        const cap = s?.monthly_cap ?? null
        return (
          <div key={e.search_provider}>
            <div>
              <strong>{s?.name}</strong> about {e.requests.toLocaleString()} requests a month
              {cap !== null && ` of ${cap.toLocaleString()}`}
              {!s?.key && <span className="hint"> once it has a key</span>}
            </div>
            <Meter used={e.requests} cap={cap} />
            {cap !== null && e.requests > cap && <p className="hint">Over its Monthly Cap: some searches would wait for next month.</p>}
          </div>
        )
      })}
    </div>
  )
}

// --- Screening ---------------------------------------------------------------------------------

export type ThresholdName = 'title' | 'location' | 'focus' | 'aggregator' | 'it_services'
export const THRESHOLDS: Record<ThresholdName, { label: string; help: string; low: string; high: string }> = {
  title: { label: 'Title', help: 'How well the title must match a Target Title', low: 'More postings', high: 'Closer matches' },
  location: { label: 'Location', help: 'How well the location must match an Acceptable Location', low: 'More postings', high: 'Closer matches' },
  focus: { label: 'Focus', help: 'How well the description must fit a Focus', low: 'More postings', high: 'Closer matches' },
  aggregator: { label: 'Aggregator', help: 'Reject a board that looks like a job aggregator', low: 'Reject more', high: 'Reject fewer' },
  it_services: { label: 'IT Services Firm', help: 'Reject a board that looks like an IT services firm', low: 'Reject more', high: 'Reject fewer' },
}

export function thresholdValue(d: Data, name: ThresholdName): number {
  const s = d['/api/screening']
  return name === 'aggregator' || name === 'it_services' ? s.discovery_thresholds[name] : s.posting_thresholds[name]
}

export function thresholdDefault(d: Data, name: ThresholdName): number | undefined {
  const m = d['/api/screening'].models.find((each) => each.model === d['/api/screening'].model)
  return name === 'aggregator' || name === 'it_services' ? m?.discovery[name] : m?.posting[name]
}

export function Threshold({ name }: { name: ThresholdName }) {
  const d = useData()
  const saved = thresholdValue(d, name)
  const [typed, setTyped] = useState<number | null>(null)
  const fallback = thresholdDefault(d, name)
  const value = typed ?? saved
  const info = THRESHOLDS[name]
  const changed = typed !== null && typed !== saved
  // Made up: the app previews this from the scores postings already have
  const effect = Math.round(Math.abs(value - saved) * 120)
  const posting = name === 'title' || name === 'location' || name === 'focus'
  return (
    <div className="p-threshold">
      <label>
        <span>
          <strong>{info.label}</strong> <span className="hint">{info.help}</span>
        </span>
        <input type="range" min={0} max={1} step={0.05} value={value} onChange={(e) => setTyped(Number(e.target.value))} />
      </label>
      <output>{value.toFixed(2)}</output>
      <div className="p-ends hint">
        <span>{info.low}</span>
        <span>
          {value !== fallback && fallback !== undefined && `default ${fallback.toFixed(2)}`}
        </span>
        <span>{info.high}</span>
      </div>
      {changed && (
        <div className="p-inline p-preview">
          <span>
            {posting ? (value < saved ? `About ${effect} more postings would screen in (made-up number).` : `About ${effect} postings would screen out (made-up number).`) : 'Applies to boards checked from now on.'}
          </span>
          <button
            type="button"
            onClick={() => {
              change(`${info.label} threshold`, (x) => {
                const t = x['/api/screening']
                if (name === 'aggregator' || name === 'it_services') t.discovery_thresholds[name] = value
                else t.posting_thresholds[name] = value
              })
              setTyped(null)
            }}
          >
            Save
          </button>
          <button type="button" className="p-quiet" onClick={() => setTyped(null)}>
            Discard
          </button>
        </div>
      )}
    </div>
  )
}

export function ScreeningModel() {
  const s = useData()['/api/screening']
  return (
    <Pick
      hideLabel
      label="Screening model"
      names={Object.fromEntries(s.models.map((m) => [m.model, m.model]))}
      value={s.model}
      onPick={(model) => {
        if (!window.confirm(`Switch Screening to ${model}?\n\nAll five thresholds go back to its defaults, and every open posting is screened again.`)) return
        change('Screening model', (x) => {
          const t = x['/api/screening']
          const m = t.models.find((each) => each.model === model)
          if (m) Object.assign(t, { model, posting_thresholds: m.posting, discovery_thresholds: m.discovery })
        })
      }}
    />
  )
}

export function UsageTable() {
  const rows = useData()['/api/settings/llm-usage'].tokens
  return (
    <table className="p-table" aria-label="Usage this month">
      <thead>
        <tr>
          <th>Step</th>
          <th>Model</th>
          <th className="num">Calls</th>
          <th className="num">Cost</th>
        </tr>
      </thead>
      <tbody>
        {[...rows].sort((a, b) => (b.cost ?? 0) - (a.cost ?? 0)).map((r) => (
          <tr key={`${r.model}${r.step}`}>
            <td>{STEP_NAMES[r.step]}</td>
            <td>{r.model}</td>
            <td className="num">{r.calls.toLocaleString()}</td>
            <td className="num">{usd(r.cost)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
