// PROTOTYPE (#214), throwaway. B: the way a posting travels is the navigation. Each stage holds
// everything that shapes it; what stages share (accounts, models) sits below them.
import { type ReactNode, useState } from 'react'
import { age } from '../age'
import { Badge } from '../Badge'
import { AtsGrid, type Company, EstimateBars, Help, KeyControl, type Limit, LimitControl, Meter, ModelCatalog, ProblemNote, ScreeningModel, SearchField, StepModel, Threshold, type ThresholdName, amount, companies, companyLimit, limits, stepChoice, thresholdDefault, thresholdValue, usd } from './controls'
import { accountsAs } from './Switcher'
import { type Data, type Problem, catalog, problems, spentOn, useData } from './store'

type Stage = { id: string; name: string; does: string; runsOn: (d: Data) => string; steps: string[]; troubled: (p: Problem) => boolean }

const usesProvider = (d: Data, step: string) => d['/api/settings/defaults'].find((s) => s.step === step)?.choice?.provider

const STAGES: Stage[] = [
  { id: 'discover', name: 'Discover', does: 'Finds companies', runsOn: (d) => d['/api/settings/search-providers'].filter((s) => s.key && s.frequency !== 'off').map((s) => s.name).join(' + ') || 'Not searching', steps: ['location_search_words', 'board_check'], troubled: (p) => p.id === 'no-search' || p.about === 'serper' || p.about === 'brave' },
  { id: 'screen', name: 'Screen', does: 'Drops what does not fit', runsOn: (d) => d['/api/screening'].model, steps: ['screening'], troubled: (p) => p.about === 'google' },
  { id: 'read', name: 'Read', does: 'Pulls out the facts', runsOn: (d) => stepChoice(d, 'extraction'), steps: ['extraction'], troubled: () => false },
  { id: 'evaluate', name: 'Evaluate', does: 'Judges the fit', runsOn: (d) => stepChoice(d, 'evaluation'), steps: ['evaluation'], troubled: () => false },
  { id: 'write', name: 'Write', does: 'Drafts Cover Letters', runsOn: (d) => stepChoice(d, 'cover_letter'), steps: ['cover_letter'], troubled: () => false },
]
const STEP_OF: Record<string, string> = { read: 'extraction', evaluate: 'evaluation', write: 'cover_letter' }

/** What troubles a stage: its own problems, and those of the Provider its model is on. A cap never
 * holds up Write, which only runs when asked. */
function troubles(d: Data, stage: Stage): Problem[] {
  const step = STEP_OF[stage.id]
  const provider = step && usesProvider(d, step)
  return problems(d).filter((p) => stage.troubled(p) || (p.id === 'first-run' && stage.id !== 'write') || (provider && p.about === provider && (stage.id !== 'write' || p.tone === 'bad')))
}

/** The page that fixes a problem. */
const fixedIn = (p: Problem) => (p.id === 'first-run' ? 'discover' : 'accounts')
const PAGE_NAMES = { discover: 'Discover', accounts: 'Accounts' }

function Count({ of }: { of: Problem[] }) {
  if (of.length === 0) return null
  return <span className={`p-dot ${of.some((p) => p.tone === 'bad') ? 'bad' : 'warn'}`}>{of.length}</span>
}

export function VariantB({ sub }: { sub: string }) {
  const d = useData()
  const at = ['accounts', 'models', ...STAGES.map((s) => s.id)].includes(sub) ? sub : 'discover'
  const stage = STAGES.find((s) => s.id === at)
  const all = problems(d)
  const accounts = companies(d)
  const spent = limits(d).filter((l) => l.unit === 'usd' && l.id !== 'first-run').reduce((n, l) => n + (l.used ?? 0), 0)
  return (
    <section>
      <h2>Settings</h2>
      <p className="hint">What happens to a posting, from left to right. Pick a stage to change how it works.</p>
      <nav aria-label="Settings">
        <ol className="b-flow">
          {STAGES.map((s) => {
            const bad = troubles(d, s)
            return (
              <li key={s.id}>
                <a href={`#/settings/${s.id}`} aria-current={s.id === at ? 'page' : undefined}>
                  <span className="b-name">
                    {s.name}
                    {bad.length > 0 && <span className={`p-dot ${bad.some((p) => p.tone === 'bad') ? 'bad' : 'warn'}`} title={bad.map((p) => p.title).join('. ')}>!</span>}
                  </span>
                  <span className="hint">{s.does}</span>
                  <span className="b-on">{s.runsOn(d)}</span>
                  <span className="hint">{usd(spentOn(d, s.steps).cost)} this month</span>
                </a>
              </li>
            )
          })}
        </ol>
        <div className="b-shared">
          <a href="#/settings/accounts" aria-current={at === 'accounts' ? 'page' : undefined}>
            <strong>Accounts</strong>
            <Count of={all.filter((p) => fixedIn(p) === 'accounts')} />
            <span className="hint">
              {accounts.filter((c) => c.key).length} of {accounts.length} keys, {usd(spent)} spent this month
            </span>
          </a>
          <a href="#/settings/models" aria-current={at === 'models' ? 'page' : undefined}>
            <strong>Models and prices</strong>
            <span className="hint">{catalog(d).filter((m) => !m.hidden).length} offered to the stages above</span>
          </a>
        </div>
      </nav>
      {at === 'accounts' && accountsAs === 'panels' && <AccountPanels />}
      <div className="b-panel panel" hidden={at === 'accounts' && accountsAs === 'panels'}>
        {stage && (
          <>
            {troubles(d, stage).map((p) => (
              <ProblemNote key={p.id} problem={p} action={fixedIn(p) !== at && <a href={`#/settings/${fixedIn(p)}`}>Fix in {PAGE_NAMES[fixedIn(p)]}</a>} />
            ))}
            {at === 'discover' && <Discover />}
            {at === 'screen' && <Screen />}
            {at === 'read' && <OneModel step="extraction" title="Read" say="Reads the salary, technologies and other facts out of a posting that screened in, or one you add yourself." />}
            {at === 'evaluate' && <OneModel step="evaluation" title="Evaluate" say="Judges a posting against your Career Profile, Deal Breakers and Preferences. The most expensive stage." links={[['#/career-profile', 'Career Profile'], ['#/deal-breakers', 'Deal Breakers'], ['#/preferences', 'Preferences']]} />}
            {at === 'write' && <OneModel step="cover_letter" title="Write" say="Drafts a Cover Letter when you ask for one, never by itself." links={[['#/writing-guide', 'Writing Guide']]} />}
          </>
        )}
        {at === 'accounts' && accountsAs === 'rows' && <Accounts />}
        {at === 'models' && (
          <>
            <h3>Models and prices</h3>
            <p className="hint">What each stage can choose from. Automatic work never runs on a model without a price.</p>
            <ModelCatalog />
          </>
        )}
      </div>
    </section>
  )
}

function Field({ label, say, children }: { label: string; say?: string; children: ReactNode }) {
  return (
    <div className="b-field">
      <div>
        <strong>{label}</strong>
        {say && <span className="hint">{say}</span>}
      </div>
      <div>{children}</div>
    </div>
  )
}

function Discover() {
  const d = useData()
  return (
    <>
      <h3>Discover</h3>
      <Field label="What it looks for" say="Your Target Titles and Acceptable Locations">
        <a href="#/screening-rules">Screening Rules</a>
      </Field>
      <Field label="Through" say="The Search Providers it asks">
        {d['/api/settings/search-providers'].map((s) => (
          <div key={s.search_provider} className="b-provider">
            <div>
              <strong>{s.name}</strong>
              {!s.key && <span className="hint">No key yet</span>}
            </div>
            <SearchField id={s.search_provider} field="frequency" />
            <SearchField id={s.search_provider} field="pages" />
            <SearchField id={s.search_provider} field="freshness" />
            {s.fresh_runs && <SearchField id={s.search_provider} field="full_sweep" />}
          </div>
        ))}
        <Help label="What Fresh Runs and Full Sweeps are">
          <p>A Fresh Run asks only for recent pages, so it is cheaper. A Full Sweep finds pages however old, so it also catches companies whose jobs went up long ago.</p>
          <p>The first search of an ATS is always a Full Sweep. After it, Serper makes Fresh Runs, with a Full Sweep now and then. Brave makes Full Sweeps only.</p>
        </Help>
      </Field>
      <Field label="Where" say="The ATSs whose boards are searched">
        <AtsGrid />
      </Field>
      <Field label="Which adds up to" say="Of each Monthly Cap">
        <EstimateBars />
      </Field>
      <Field label="First Run Budget" say="One-off, for the work the first search of each ATS brings in">
        <BudgetUse />
        <FirstRunHelp />
      </Field>
      <Field label="New companies" say="Spreads a large find over days">
        <LimitControl limit={companyLimit(d)} />
      </Field>
      <Field label="Search words" say="The model that writes a location's search words">
        <StepModel step="location_search_words" />
      </Field>
      <Advanced what="Which boards to reject" thresholds={['aggregator', 'it_services']}>
        <Field label="Boards to reject" say="Checked once, when a company is found">
          <Threshold name="aggregator" />
          <Threshold name="it_services" />
        </Field>
      </Advanced>
    </>
  )
}

function Screen() {
  return (
    <>
      <h3>Screen</h3>
      <Field label="What must match" say="Target Titles, Focuses, Acceptable Locations">
        <a href="#/screening-rules">Screening Rules</a>
      </Field>
      <Field label="Model" say="Also checks the boards Discover finds">
        <ScreeningModel />
      </Field>
      <Advanced what="How strict Screening is" thresholds={['title', 'location', 'focus']}>
        <Field label="How strict" say="The score a posting must reach">
          <Threshold name="title" />
          <Threshold name="location" />
          <Threshold name="focus" />
        </Field>
      </Advanced>
    </>
  )
}

function OneModel({ step, title, say, links }: { step: string; title: string; say: string; links?: [string, string][] }) {
  const d = useData()
  const spent = spentOn(d, [step])
  return (
    <>
      <h3>{title}</h3>
      <p className="hint">{say}</p>
      <Field label="Model">
        <StepModel step={step} />
      </Field>
      {links && (
        <Field label="What it goes by">
          <span className="p-inline">
            {links.map(([href, label]) => (
              <a key={href} href={href}>
                {label}
              </a>
            ))}
          </span>
        </Field>
      )}
      <Field label="This month">
        {usd(spent.cost)} for {spent.calls.toLocaleString()} calls{spent.calls > 0 && `, about ${usd(spent.cost / spent.calls)} each`}
      </Field>
    </>
  )
}

/** What was used of a limit, and the limit itself. */
function LimitUse({ limit }: { limit: Limit }) {
  return (
    <div className="b-use">
      <div className="p-spread">
        <span>{amount(limit, limit.used)} used</span>
        <span className="hint">of {amount(limit, limit.value).toLowerCase()}</span>
      </div>
      <Meter used={limit.used ?? 0} cap={limit.value} />
      <LimitControl limit={limit} />
    </div>
  )
}

const KINDS = [
  { kind: 'llm', title: 'LLM Providers', say: 'Screen, read, evaluate and write. You need at least one.' },
  { kind: 'search', title: 'Search Providers', say: 'Find companies for Discover. Without one, it does not search.' },
] as const

function Accounts() {
  const d = useData()
  const all = companies(d)
  const found = problems(d)
  return (
    <>
      <h3>Accounts</h3>
      <p className="hint">Each company the app pays, with its key, its Monthly Cap and what it used of it. At its cap, automatic work on it waits.</p>
      {KINDS.map(({ kind, title, say }) => (
        <section key={kind} className="b-kind" aria-label={title}>
          <h4>{title}</h4>
          <p className="hint">{say}</p>
          {all.filter((c) => c.kind === kind).map((c) => {
            const limit = limits(d).find((l) => l.id === c.id)
            return (
              <section key={c.id} className="b-company" aria-label={c.name}>
                <header>
                  <strong>{c.name}</strong>
                  <span className="hint">{c.use}</span>
                </header>
                <KeyControl company={c} />
                {limit && <LimitUse limit={limit} />}
                {found.filter((p) => p.about === c.id).map((p) => (
                  <ProblemNote key={p.id} problem={p} />
                ))}
              </section>
            )
          })}
        </section>
      ))}
      <Help label="What happens to my keys, and what is sent">
        <p>A key is checked with its company before it is saved, and never shown in full again. Screening sends Google each pulled posting and your Screening Rules, never your Career Profile or other User Inputs.</p>
      </Help>
    </>
  )
}

/** The second take on Accounts: a panel for each kind, its companies side by side in it. What is
 * set is read first; the controls open on Edit. */
function AccountPanels() {
  const d = useData()
  const all = companies(d)
  return (
    <>
      {KINDS.map(({ kind, title, say }) => {
        const mine = all.filter((c) => c.kind === kind)
        const used = limits(d).filter((l) => mine.some((c) => c.id === l.id)).reduce((n, l) => n + (l.used ?? 0), 0)
        return (
          <section key={kind} className="panel b-accounts" aria-label={title}>
            <header>
              <div>
                <h3>{title}</h3>
                <p className="hint">{say}</p>
              </div>
              <p className="b-total">
                <strong>{kind === 'llm' ? usd(used) : used.toLocaleString()}</strong>
                <span className="hint">{kind === 'llm' ? 'this month' : 'requests this month'}</span>
              </p>
            </header>
            <div className={`b-columns ${kind}`}>
              {mine.map((c) => (
                <Account key={c.id} company={c} />
              ))}
            </div>
          </section>
        )
      })}
      <Help label="What happens to my keys, and what is sent">
        <p>A key is checked with its company before it is saved, and never shown in full again. Screening sends Google each pulled posting and your Screening Rules, never your Career Profile or other User Inputs.</p>
      </Help>
    </>
  )
}

function Account({ company: c }: { company: Company }) {
  const d = useData()
  const [editing, setEditing] = useState(false)
  const limit = limits(d).find((l) => l.id === c.id)
  const found = problems(d).filter((p) => p.about === c.id)
  const refused = found.some((p) => p.id.startsWith('refused'))
  const capped = found.some((p) => p.id.startsWith('cap-'))
  return (
    <section className="b-account" aria-label={c.name}>
      <header>
        <strong>{c.name}</strong>
        {!c.key ? <Badge>No key</Badge> : refused ? <Badge tone="bad">Key expired</Badge> : capped ? <Badge tone="warn">At its cap</Badge> : <Badge tone="good">Ready</Badge>}
        <span className="hint">{c.use}</span>
      </header>
      {c.key && limit && !editing && (
        <div>
          <p className="b-figure">
            <strong>{amount(limit, limit.used)}</strong>{' '}
            <span className="hint">{limit.value === null ? 'used, no cap' : `of ${amount(limit, limit.value)}${limit.unit === 'usd' ? '' : ' requests'}`}</span>
          </p>
          <Meter used={limit.used ?? 0} cap={limit.value} />
        </div>
      )}
      {found.map((p) => (
        <p key={p.id} className={`b-why ${p.tone}`}>
          {p.detail}
        </p>
      ))}
      {c.key && editing && limit && (
        <div className="b-edit">
          <span>Key</span>
          <KeyControl company={c} />
          <span>Monthly Cap</span>
          <LimitControl limit={limit} />
        </div>
      )}
      <footer>
        {c.key ? (
          <>
            {!editing && (
              <span className="hint">
                <code>{c.key.masked}</code> saved {age(c.key.saved_at)}
              </span>
            )}
            <button type="button" aria-label={`${editing ? 'Done with' : 'Edit'} ${c.name}`} onClick={() => setEditing(!editing)}>
              {editing ? 'Done' : 'Edit'}
            </button>
          </>
        ) : (
          <KeyControl company={c} />
        )}
      </footer>
    </section>
  )
}

// --- The First Run Budget --------------------------------------------

function FirstRunHelp() {
  return (
    <Help label="What a First Run is">
      <p>The first time an ATS is searched, many companies turn up at once, and all their matching postings are screened, read and evaluated. That is the ATS's First Run, and it can take days.</p>
      <p>It draws on this one-off budget, not on the Monthly Caps, and no new month renews it. Once it is spent, First Runs wait until you raise it. Everything else goes on.</p>
    </Help>
  )
}

function BudgetUse() {
  const budget = limits(useData()).find((l) => l.id === 'first-run')
  return budget ? <LimitUse limit={budget} /> : null
}

// --- The Advanced gate --------------------------------------------------------------------------

/** Closed until asked for. It says what is inside, and whether any of it was changed, so that a
 * changed threshold is never out of sight and out of mind. */
function Advanced({ what, thresholds, children }: { what: string; thresholds: ThresholdName[]; children: ReactNode }) {
  const d = useData()
  const changed = thresholds.filter((name) => thresholdValue(d, name) !== thresholdDefault(d, name)).length
  return (
    <details className="b-advanced">
      <summary>
        <strong>Advanced</strong> <span className="hint">{what}</span>
        {changed > 0 && <Badge tone="accent">{changed} changed</Badge>}
      </summary>
      {children}
    </details>
  )
}
