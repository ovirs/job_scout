// PROTOTYPE (#214), throwaway. A: one page per area, with a sub-navigation beside it.
import type { ReactNode } from 'react'
import { AtsGrid, EstimateBars, Help, KeyControl, LimitControl, Meter, ModelCatalog, ProblemNote, ScreeningModel, SearchProviderTable, StepModel, Threshold, UsageTable, amount, companies, companyLimit, limits } from './controls'
import { type Area, catalog, problems, useData } from './store'

const AREAS: { id: Area; label: string }[] = [
  { id: 'keys', label: 'Keys' },
  { id: 'models', label: 'Models' },
  { id: 'discovery', label: 'Discovery' },
  { id: 'screening', label: 'Screening' },
  { id: 'budgets', label: 'Budgets & usage' },
]

export function VariantA({ sub }: { sub: string }) {
  const d = useData()
  const area = AREAS.find((each) => each.id === sub) ?? AREAS[0]!
  const all = problems(d)
  const spent = limits(d).filter((l) => l.unit === 'usd' && l.id !== 'first-run').reduce((n, l) => n + (l.used ?? 0), 0)
  const keys = companies(d)
  const says: Record<Area, string> = {
    keys: `${keys.filter((k) => k.key).length} of ${keys.length} added`,
    models: `${catalog(d).filter((m) => !m.hidden).length} offered`,
    discovery: `${d['/api/settings/atss'].filter((a) => a.frequency !== 'off').length} ATSs searched`,
    screening: d['/api/screening'].model,
    budgets: `$${spent.toFixed(2)} this month`,
  }
  return (
    <section>
      <h2>Settings</h2>
      <div className="a-layout">
        <nav className="a-nav" aria-label="Settings">
          {AREAS.map((each) => {
            const mine = all.filter((p) => p.area === each.id)
            return (
              <a key={each.id} href={`#/settings/${each.id}`} aria-current={each === area ? 'page' : undefined}>
                <span>
                  {each.label}
                  {mine.length > 0 && <span className={`p-dot ${mine.some((p) => p.tone === 'bad') ? 'bad' : 'warn'}`}>{mine.length}</span>}
                </span>
                <small>{says[each.id]}</small>
              </a>
            )
          })}
        </nav>
        <div className="a-page">
          {all.filter((p) => p.area === area.id).map((p) => (
            <ProblemNote key={p.id} problem={p} />
          ))}
          {area.id === 'keys' && <Keys />}
          {area.id === 'models' && <Models />}
          {area.id === 'discovery' && <Discovery />}
          {area.id === 'screening' && <Screening />}
          {area.id === 'budgets' && <Budgets />}
        </div>
      </div>
    </section>
  )
}

function Block({ title, say, children }: { title: string; say?: string; children: ReactNode }) {
  return (
    <section className="a-block">
      <h3>{title}</h3>
      {say && <p className="hint">{say}</p>}
      {children}
    </section>
  )
}

function Keys() {
  const all = companies(useData())
  const list = (kind: 'llm' | 'search') => (
    <ul className="rows">
      {all.filter((c) => c.kind === kind).map((c) => (
        <li key={c.id} className="p-row">
          <span>
            <strong>{c.name}</strong>
            <span className="hint">{c.use}</span>
          </span>
          <KeyControl company={c} />
        </li>
      ))}
    </ul>
  )
  return (
    <>
      <Block title="LLM Providers" say="Read, evaluate and write. You need at least one.">
        {list('llm')}
      </Block>
      <Block title="Search Providers" say="Find companies for Discovery. Without one, Discovery does not search.">
        {list('search')}
      </Block>
      <Help label="What happens to my keys, and what is sent">
        <p>A key is checked with its company before it is saved, and never shown in full again. A Search Provider's check counts as one request on your plan.</p>
        <p>Screening sends Google each pulled posting and your Screening Rules, never your Career Profile, Preferences, Deal Breakers or Writing Guide.</p>
      </Help>
    </>
  )
}

function Models() {
  const steps = useData()['/api/settings/defaults']
  return (
    <>
      <Block title="Which model does what" say="Used for new runs. You can still pick another model for a single run.">
        <ul className="rows">
          {steps.map((s) => (
            <li key={s.step} className="p-row">
              <strong>{s.name}</strong>
              <StepModel step={s.step} />
            </li>
          ))}
          <li className="p-row">
            <span>
              <strong>Screening postings and boards</strong>
              <span className="hint">Google only</span>
            </span>
            <a href="#/settings/screening">Set under Screening</a>
          </li>
        </ul>
      </Block>
      <Block title="Models offered" say="Hide those you never use. Automatic work never runs on a model without a price.">
        <ModelCatalog />
      </Block>
    </>
  )
}

function Discovery() {
  return (
    <>
      <Block title="A month at these settings">
        <EstimateBars />
      </Block>
      <Block title="Search Providers">
        <SearchProviderTable />
        <Help label="What Fresh Runs and Full Sweeps are">
          <p>A Search's first run on an ATS is a Full Sweep, which finds pages however old. After it, Serper runs cheaper Fresh Runs that ask only for recent pages, with a Full Sweep now and then. Brave runs Full Sweeps only.</p>
        </Help>
      </Block>
      <Block title="ATSs" say="Each Search runs as often as the least frequent of its Target Title, the ATS and the Search Provider.">
        <AtsGrid />
      </Block>
      <Block title="New companies a day" say="Spreads a large find over several days.">
        <CompanyLimit />
      </Block>
    </>
  )
}

function CompanyLimit() {
  return <LimitControl limit={companyLimit(useData())} />
}

function Screening() {
  return (
    <>
      <Block title="Model" say="Switching puts the thresholds back to the new model's defaults and screens every open posting again.">
        <ScreeningModel />
      </Block>
      <Block title="Postings" say="The score a posting must reach on each question to screen in.">
        <Threshold name="title" />
        <Threshold name="location" />
        <Threshold name="focus" />
      </Block>
      <Block title="Boards Discovery finds" say="The score at which a new company's board is rejected.">
        <Threshold name="aggregator" />
        <Threshold name="it_services" />
      </Block>
    </>
  )
}

function Budgets() {
  const all = limits(useData())
  return (
    <>
      <Block title="Limits" say="At a limit, automatic work waits. Work you start yourself always runs.">
        <table className="p-table">
          <thead>
            <tr>
              <th>For</th>
              <th>Used</th>
              <th>Limit</th>
            </tr>
          </thead>
          <tbody>
            {all.map((l) => (
              <tr key={l.id}>
                <td>
                  <strong>{l.name}</strong>
                </td>
                <td className="a-used">
                  {amount(l, l.used)} <Meter used={l.used ?? 0} cap={l.value} />
                </td>
                <td>
                  <LimitControl limit={l} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <Help label="What counts toward which limit">
          <p>Every call counts toward its Provider's Monthly Cap, except those of First Runs, which draw on the First Run Budget. No new month renews that budget.</p>
        </Help>
      </Block>
      <Block title="Spent this month">
        <UsageTable />
        <p>
          <a href="#/costs">Costs</a> has past months and daily figures.
        </p>
      </Block>
    </>
  )
}
