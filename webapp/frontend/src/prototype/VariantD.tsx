// PROTOTYPE (#214), throwaway. D: hardly any Settings page. A setting lives on the page about the
// thing it shapes: Searches, Screening Rules, Costs. Only keys and models stay behind.
import type { ReactNode } from 'react'
import { CostsPage } from '../CostsPage'
import { ScreeningRulesPage } from '../ScreeningRulesPage'
import { SearchesPage } from '../SearchesPage'
import { AtsGrid, EstimateBars, Help, KeyControl, LimitControl, Meter, ModelCatalog, ProblemNote, ScreeningModel, SearchProviderTable, StepModel, Threshold, amount, companies, companyLimit, limits } from './controls'
import { type Data, type Problem, problems, useData } from './store'

/** The problems each page of the main navigation can fix, which its link shows. */
export function homeProblems(d: Data): Record<string, Problem[]> {
  const all = problems(d)
  return {
    '#/searches': all.filter((p) => p.id === 'no-search' || ['serper', 'brave'].includes(p.about ?? '')),
    '#/screening-rules': [],
    '#/costs': all.filter((p) => p.area === 'budgets' && !['serper', 'brave'].includes(p.about ?? '')),
    '#/settings': all.filter((p) => p.area === 'keys' && p.id !== 'no-search'),
  }
}

function Tabs({ page, sub, tabs }: { page: string; sub: string; tabs: [string, string][] }) {
  return (
    <nav className="d-tabs" aria-label="On this page">
      {tabs.map(([id, label]) => (
        <a key={id} href={id ? `${page}/${id}` : page} aria-current={sub === id ? 'page' : undefined}>
          {label}
        </a>
      ))}
    </nav>
  )
}

function Card({ title, say, children }: { title: string; say?: string; children: ReactNode }) {
  return (
    <section className="panel d-card">
      <h3>{title}</h3>
      {say && <p className="hint">{say}</p>}
      {children}
    </section>
  )
}

/** Searches, Screening Rules, Costs and Settings as variant D has them; null for other pages. */
export function VariantD({ page, sub }: { page: string; sub: string }) {
  const d = useData()
  const notes = (homeProblems(d)[page] ?? []).map((p) => <ProblemNote key={p.id} problem={p} />)
  if (page === '#/searches')
    return (
      <>
        <Tabs page={page} sub={sub} tabs={[['', 'Searches'], ['setup', 'Sources and schedule']]} />
        {sub === 'setup' ? (
          <section>
            <h2>Sources and schedule</h2>
            {notes}
            <Card title="Search Providers">
              <ul className="rows">
                {companies(d).filter((c) => c.kind === 'search').map((c) => {
                  const limit = limits(d).find((l) => l.id === c.id)
                  return (
                    <li key={c.id} className="p-row">
                      <span>
                        <strong>{c.name}</strong>
                        <span className="hint">{c.use}</span>
                      </span>
                      <div className="d-stack">
                        <KeyControl company={c} />
                        {limit && <LimitControl limit={limit} />}
                      </div>
                    </li>
                  )
                })}
              </ul>
              <SearchProviderTable />
            </Card>
            <div className="d-pair">
              <Card title="ATSs searched">
                <AtsGrid />
              </Card>
              <div>
                <Card title="A month at these settings">
                  <EstimateBars />
                </Card>
                <Card title="New companies a day" say="Spreads a large find over several days.">
                  <LimitControl limit={companyLimit(d)} />
                </Card>
              </div>
            </div>
          </section>
        ) : (
          <SearchesPage />
        )}
      </>
    )
  if (page === '#/screening-rules')
    return (
      <>
        <Tabs page={page} sub={sub} tabs={[['', 'Rules'], ['tuning', 'How strictly they apply']]} />
        {sub === 'tuning' ? (
          <section>
            <h2>How strictly your rules apply</h2>
            <div className="d-pair">
              <Card title="Postings" say="The score a posting must reach on each question to screen in.">
                <Threshold name="title" />
                <Threshold name="location" />
                <Threshold name="focus" />
              </Card>
              <div>
                <Card title="Boards Discovery finds" say="The score at which a new company is rejected.">
                  <Threshold name="aggregator" />
                  <Threshold name="it_services" />
                </Card>
                <Card title="Screening model" say="Switching resets the thresholds, and screens every open posting again.">
                  <ScreeningModel />
                </Card>
              </div>
            </div>
          </section>
        ) : (
          <ScreeningRulesPage />
        )}
      </>
    )
  if (page === '#/costs')
    return (
      <>
        <Tabs page={page} sub={sub} tabs={[['', 'What was spent'], ['limits', 'Limits']]} />
        {sub === 'limits' ? (
          <section>
            <h2>Limits</h2>
            {notes}
            <p>At a limit, automatic work waits. Work you start yourself always runs.</p>
            <div className="d-limits">
              {limits(d).map((l) => (
                <Card key={l.id} title={l.name}>
                  <div className="d-big">{amount(l, l.used)}</div>
                  <Meter used={l.used ?? 0} cap={l.value} />
                  <LimitControl limit={l} />
                </Card>
              ))}
            </div>
          </section>
        ) : (
          <CostsPage />
        )}
      </>
    )
  return (
    <section>
      <h2>Models and keys</h2>
      {notes}
      <Card title="LLM Providers">
        <ul className="rows">
          {companies(d).filter((c) => c.kind === 'llm').map((c) => (
            <li key={c.id} className="p-row">
              <span>
                <strong>{c.name}</strong>
                <span className="hint">{c.use}</span>
              </span>
              <KeyControl company={c} />
            </li>
          ))}
        </ul>
        <Help label="What happens to my keys, and what is sent">
          <p>A key is checked with its company before it is saved, and never shown in full again. Screening sends Google each pulled posting and your Screening Rules, never your Career Profile or other User Inputs.</p>
        </Help>
      </Card>
      <Card title="Which model does what">
        <ul className="rows">
          {d['/api/settings/defaults'].map((s) => (
            <li key={s.step} className="p-row">
              <strong>{s.name}</strong>
              <StepModel step={s.step} />
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Models offered">
        <ModelCatalog />
      </Card>
      <p className="hint">
        Looking for something else? <a href="#/searches/setup">Search keys and schedule</a> are under Searches, <a href="#/screening-rules/tuning">thresholds</a> under Screening Rules, and <a href="#/costs/limits">caps</a> under Costs.
      </p>
    </section>
  )
}
