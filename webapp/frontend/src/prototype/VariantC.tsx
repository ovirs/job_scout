// PROTOTYPE (#214), throwaway. C: one dense sheet of every setting and its value, searched rather
// than navigated; a row opens its editor and its explanation in a drawer.
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { FREQUENCY_NAMES } from '../FrequencyPicker'
import type { Frequency } from '../api/types.gen'
import { Badge } from '../Badge'
import { EstimateBars, FRESH, KeyControl, type Limit, LimitControl, Meter, ModelCatalog, Pick, ProblemNote, SWEEPS, ScreeningModel, SearchField, StepModel, THRESHOLDS, Threshold, UsageTable, amount, companies, companyLimit, limits, setAts, stepChoice, thresholdValue, usd } from './controls'
import { type Data, catalog, problems, useData } from './store'

type Row = { id: string; group: string; label: string; value: string; default?: string; words?: string; problem?: string; tone?: 'bad' | 'warn'; meter?: [number, number | null]; help: string; editor: ReactNode; wide?: boolean }

const CAPS: Record<string, string> = { anthropic: '$25.00', openai: '$25.00', google: '$25.00', serper: '2,000', brave: '900', 'first-run': '$75.00' }

function rowsOf(d: Data): Row[] {
  const found = problems(d)
  const about = (id: string, area: string) => {
    const p = found.find((each) => each.about === id && each.area === area)
    return p ? { problem: p.id, tone: p.tone } : {}
  }
  const limitRow = (l: Limit, group: string, label: string, help: string): Row => ({
    id: `limit-${l.id}`, group, label, value: l.used === null ? `${amount(l, l.value)} ${l.per}` : `${amount(l, l.used)} of ${amount(l, l.value).toLowerCase()}`,
    ...(l.used === null ? {} : { meter: [l.used, l.value] as [number, number | null] }), words: 'budget cap spend money limit usage', help, editor: <LimitControl limit={l} />, ...about(l.id, 'budgets'),
  })
  const offered = catalog(d).filter((m) => !m.hidden)
  return [
    ...companies(d).map((c): Row => ({ id: `key-${c.id}`, group: 'Keys', label: c.name, value: c.key ? c.key.masked : 'No key', words: 'api key provider account', help: `${c.use}. A key is checked with ${c.name} before it is saved, and never shown in full again.`, editor: <KeyControl company={c} />, ...about(c.id, 'keys') })),
    ...d['/api/settings/defaults'].map((s): Row => ({ id: `model-${s.step}`, group: 'Models', label: s.name, value: stepChoice(d, s.step), ...(s.recommended ? { default: `${catalog(d).find((m) => m.id === s.recommended?.model)?.name ?? s.recommended.model}${s.recommended.effort ? `, ${s.recommended.effort}` : ''}` } : {}), words: 'default step effort model llm', help: 'New runs of this step use this model. You can still pick another for a single run.', editor: <StepModel step={s.step} /> })),
    { id: 'model-screening', group: 'Models', label: 'Screening postings and boards', value: d['/api/screening'].model, default: 'gemini-decision-2', words: 'google decision', help: "Switching puts all five thresholds back to the new model's defaults, and screens every open posting again.", editor: <ScreeningModel /> },
    { id: 'models-offered', group: 'Models', label: 'Models offered, and prices', value: `${offered.length} offered, ${offered.filter((m) => !m.price?.price).length} with no price`, words: 'hide price cost snapshot catalogue', help: 'Hide those you never use. Automatic work never runs on a model without a price.', editor: <ModelCatalog />, wide: true },
    ...d['/api/settings/search-providers'].flatMap((s): Row[] => {
      const id = s.search_provider
      const row = (field: 'frequency' | 'pages' | 'freshness' | 'full_sweep', label: string, value: string, fallback: string, help: string): Row => ({ id: `${id}-${field}`, group: 'Discovery', label: `${s.name}: ${label}`, value, default: fallback, words: 'search provider schedule', help, editor: <><SearchField id={id} field={field} /><h4>A month at these settings</h4><EstimateBars /></> })
      return [
        row('frequency', 'how often', FREQUENCY_NAMES[s.frequency], id === 'serper' ? 'Daily' : 'Weekly', 'Each Search runs as often as the least frequent of its Target Title, the ATS and the Search Provider.'),
        row('pages', 'pages a run', String(s.pages), id === 'serper' ? '6' : '2', 'Each page read is one request.'),
        ...(s.fresh_runs
          ? [
              row('freshness', 'Fresh Runs', FRESH[s.fresh_runs.freshness], 'Past week', 'Fresh Runs ask only for pages published recently, which costs less.'),
              row('full_sweep', 'Full Sweeps', SWEEPS[s.fresh_runs.full_sweep], 'Every 4 weeks', 'A Full Sweep finds pages however old.'),
            ]
          : []),
      ]
    }),
    ...d['/api/settings/atss'].map((a): Row => ({ id: `ats-${a.name}`, group: 'Discovery', label: `Search ${a.label}`, value: FREQUENCY_NAMES[a.frequency], default: a.supported ? 'Every 3 days' : 'Off', words: 'ats board frequency leads', help: a.supported ? 'Companies found here join your Watchlist.' : 'What is found here becomes Leads: no Pipeline supports this ATS yet.', editor: <Pick<Frequency> label={`Search ${a.label}`} names={FREQUENCY_NAMES} value={a.frequency} onPick={(v) => setAts(a.name, a.label, v)} /> })),
    { ...limitRow(companyLimit(d), 'Discovery', 'New companies', 'Spreads a large find over several days.'), default: '50 a day' },
    ...(Object.keys(THRESHOLDS) as (keyof typeof THRESHOLDS)[]).map((name): Row => ({ id: `threshold-${name}`, group: 'Screening', label: `${THRESHOLDS[name].label} threshold`, value: thresholdValue(d, name).toFixed(2), default: { title: '0.50', location: '0.40', focus: '0.20', aggregator: '0.40', it_services: '0.70' }[name], words: 'score strict filter', help: `${THRESHOLDS[name].help}, from 0 to 1.`, editor: <Threshold name={name} /> })),
    ...limits(d).map((l) => ({ ...limitRow(l, 'Budgets', l.id === 'first-run' ? l.name : `${l.name} a month`, l.id === 'first-run' ? 'One amount for the first search of every ATS. No new month renews it.' : 'At its limit, automatic work waits for the next month. Work you start yourself always runs.'), default: `${amount(l, l.used)} of ${CAPS[l.id]}` })),
    { id: 'usage', group: 'Budgets', label: 'Spent this month, by step', value: usd(d['/api/settings/llm-usage'].tokens.reduce((n, r) => n + (r.cost ?? 0), 0)), words: 'cost tokens calls', help: 'The Costs page has past months and daily figures.', editor: <UsageTable />, wide: true },
  ]
}

const GROUPS = ['Keys', 'Models', 'Discovery', 'Screening', 'Budgets']

export function VariantC({ sub }: { sub: string }) {
  const d = useData()
  const rows = rowsOf(d)
  const [find, setFind] = useState('')
  const [only, setOnly] = useState<'all' | 'attention' | 'changed'>('all')
  const search = useRef<HTMLInputElement>(null)
  const open = rows.find((r) => r.id === sub)
  const close = () => { window.location.hash = '#/settings' }
  const tests = { all: () => true, attention: (r: Row) => Boolean(r.problem), changed: (r: Row) => r.default !== undefined && r.default !== r.value }
  const names = { all: 'All', attention: 'Needs attention', changed: 'Changed from default' }
  const shown = rows.filter(tests[only]).filter((r) => find.toLowerCase().split(/\s+/).every((w) => `${r.group} ${r.label} ${r.value} ${r.words ?? ''}`.toLowerCase().includes(w)))

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && !(e.target as HTMLElement).closest('input, select, textarea')) {
        e.preventDefault()
        search.current?.focus()
      }
      if (e.key === 'Escape') window.location.hash = '#/settings'
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  return (
    <section className={open ? 'c-open' : undefined}>
      <h2>Settings</h2>
      <div className="c-bar">
        <input ref={search} type="search" aria-label="Find a setting" placeholder="Find a setting: cap, Serper, effort… (press /)" value={find} onChange={(e) => setFind(e.target.value)} />
        <div className="segmented" role="group" aria-label="Which settings">
          {(Object.keys(names) as (keyof typeof names)[]).map((each) => (
            <button key={each} type="button" aria-pressed={only === each} onClick={() => setOnly(each)}>
              {names[each]} {rows.filter(tests[each]).length}
            </button>
          ))}
        </div>
      </div>
      <div className="c-sheet">
        {GROUPS.filter((g) => shown.some((r) => r.group === g)).map((g) => (
          <section key={g} aria-label={g}>
            <h3>{g}</h3>
            <ul>
              {shown.filter((r) => r.group === g).map((r) => (
                <li key={r.id}>
                  <a href={`#/settings/${r.id}`} aria-current={r === open ? 'true' : undefined}>
                    <span>{r.label}</span>
                    <span className="c-value">
                      {r.problem && <span className={`p-dot ${r.tone}`}>!</span>}
                      {r.meter && r.meter[1] !== null && <Meter used={r.meter[0]} cap={r.meter[1]} />}
                      <span className={r.default !== undefined && r.default !== r.value ? 'c-changed' : undefined}>{r.value}</span>
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          </section>
        ))}
        {shown.length === 0 && <p className="hint">{only === 'attention' && !find ? 'Nothing needs attention.' : 'No setting matches.'}</p>}
      </div>
      {open && (
        <aside className={`c-drawer${open.wide ? ' wide' : ''}`} aria-label={open.label}>
          <button type="button" className="overlay-close" aria-label="Close" onClick={close}>
            ×
          </button>
          <div className="hint">{open.group}</div>
          <h3>{open.label}</h3>
          {problems(d).filter((p) => p.id === open.problem).map((p) => (
            <ProblemNote key={p.id} problem={p} />
          ))}
          <div key={open.id} className="c-editor">
            {open.editor}
          </div>
          <p>{open.help}</p>
          {open.default !== undefined && open.group !== 'Budgets' && (
            <p className="hint">
              Default: {open.default} {open.default !== open.value && <Badge tone="accent">Changed</Badge>}
            </p>
          )}
        </aside>
      )}
    </section>
  )
}
