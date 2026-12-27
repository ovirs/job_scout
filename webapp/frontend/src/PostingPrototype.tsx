// Throwaway #270. Compare split evidence, tabs and a reader on #/job-postings/:id via ?variant=A|B|C.
import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { age } from './age'
import { listJobPostingNotesOptions } from './api/@tanstack/react-query.gen'
import type {
  EvaluationRead,
  EvidenceMatch,
  JobPostingRead,
  NoteRead,
  CheckedFlag,
  DealBreakerVerdictRead,
} from './api/types.gen'
import { ApplicationStateBadge } from './ApplicationPage'
import { Badge } from './Badge'
import {
  currentOf,
  highlightsOf,
  latestOf,
  madeWith,
  RecommendationBadge,
  ScoreBadge,
} from './EvaluationPanel'
import { ExtractedFacts, WORKPLACE_TYPES } from './ExtractedFacts'
import { Highlighted, quoteKey } from './Highlighted'
import { ModelPicker, useRunChoice } from './ModelPicker'
import { PrototypeSwitcher, scenarioFor, useLayout, type Layout } from './PrototypeSwitcher'
import { Outcome, ScreeningPanel, type Screening } from './PrototypeScreening'
import { TRIAGE_LABELS } from './TriageButtons'
import './posting-prototype.css'

type Data = { posting: JobPostingRead; runs: EvaluationRead[] | null }
type Loaded = Data & { screen?: Screening; notes: NoteRead[] }
const now = () => new Date().toISOString()

// Derive missing states from the selected posting at runtime. Nothing is saved.
function scenario(data: Loaded) {
  const copy = structuredClone(data)
  const { posting: p, screen, runs, notes } = copy
  const name = scenarioFor(p.id)
  const current = currentOf(runs ?? [])
  if (['manual', 'pending', 'unscreened'].includes(name)) {
    p.screening_scores = p.screened_in = p.matched_target_title = null
    if (screen) screen.runs = []
    if (name === 'manual') {
      p.source = 'manual'
      p.ats_published_at = null
      p.pasted_text = [p.company, p.title, p.location_text, p.description].join('\n')
    } else {
      copy.runs = []
      if (name === 'pending') p.waits_for = 'screening'
    }
  }
  if (name === 'repeat' && screen?.runs[0]) {
    const recent = screen.runs[0]
    const earlier = (days: number) =>
      new Date(Date.parse(recent.at) - days * 86400000).toISOString()
    screen.runs.push(
      {
        ...recent,
        at: earlier(1),
        status: 'failed',
        scores: null,
        outcome: null,
        target: null,
        reason: 'The provider timed out before returning scores.',
      },
      { ...recent, at: earlier(2), focus_only: false, outcome: false },
    )
  }
  if (name === 'applied') {
    p.application = { id: -1, state: 'applied' }
    p.triage = { value: 'interested', origin: 'user', created_at: now(), changed_at: now() }
    notes.unshift({
      id: -1,
      job_posting_id: p.id,
      application_id: null,
      created_at: now(),
      text: 'Follow up with ' + p.company + ' next week. Ask about the team’s on-call rotation.',
    })
  }
  if (name === 'closed') p.closed_at = now()
  if (name === 'outdated' && current) current.outdated = true
  if (name === 'none') copy.runs = []
  if (name === 'anyway') p.evaluate_anyway = true
  if (['queued', 'running', 'waiting', 'stuck', 'anyway'].includes(name)) {
    const status =
      name === 'waiting' ? 'waiting' : name === 'running' || name === 'stuck' ? 'running' : 'queued'
    if (status === 'waiting') p.waits_for = 'evaluation'
    copy.runs = [
      {
        ...current,
        id: -1,
        created_at: now(),
        status,
        stuck: name === 'stuck',
        outdated: null,
        model_choice: current?.model_choice ?? null,
        model: null,
        provider: null,
        prompt_version: null,
        failure: null,
      } as EvaluationRead,
    ]
  }
  return copy
}

export function PostingPrototype({ posting, runs }: Data) {
  const id = posting.id
  const history = useQuery<Screening>({
    queryKey: ['prototype-screenings', id],
    queryFn: async () => {
      const r = await fetch('/api/prototype/job-postings/' + id + '/screenings')
      if (!r.ok) throw Error()
      return r.json()
    },
    retry: false,
  })
  const notes = useQuery(listJobPostingNotesOptions({ path: { job_posting_id: id } }))
  if (history.isPending || notes.isPending) return <p>Loading posting…</p>
  return (
    <>
      {history.isError && (
        <p role="alert">Could not load Screening history or today’s thresholds.</p>
      )}
      {notes.isError && <p role="alert">Could not load Notes.</p>}
      <Prototype initial={{ posting, runs, screen: history.data, notes: notes.data ?? [] }} />
    </>
  )
}

function Prototype({ initial }: { initial: Loaded }) {
  const [layout, setLayout] = useLayout()
  const [{ posting: p, runs, screen, notes }, setData] = useState(() => scenario(initial))
  const [active, setActive] = useState<string | null>(null)
  const [dialog, setDialog] = useState<'source' | 'application' | null>(null)
  const [draft, setDraft] = useState('')

  const current = currentOf(runs ?? [])
  const latest = latestOf(runs ?? [])
  const retry = latest?.stuck || latest?.status === 'failed'
  const run = useRunChoice('evaluation', retry ? latest?.model_choice : null)
  const busy = !retry && (latest?.status === 'running' || latest?.status === 'queued')
  const highlights = current ? highlightsOf(current) : []
  const chosen = highlights.find((h) => h.key === active)
  const field = (name: EvidenceMatch['field']) => (
    <Highlighted
      text={p[name] ?? ''}
      highlights={highlights.filter((h) => h.match.field === name)}
      active={active}
    />
  )
  const patch = (changes: Partial<JobPostingRead>) =>
    setData((old) => ({ ...old, posting: { ...old.posting, ...changes } }))
  const interested = {
    value: 'interested',
    origin: 'user',
    created_at: now(),
    changed_at: now(),
  } as const
  function show(key: string) {
    setActive(key)
    if (
      layout === 'B' ||
      (key.startsWith('verdict') &&
        violations.some((v) => key.startsWith('verdict' + v.deal_breaker_id + '-'))) ||
      window.matchMedia('(max-width: 1050px)').matches ||
      highlights.find((h) => h.key === key)?.match.field !== 'description'
    )
      setDialog('source')
  }
  const evidence = (item: CheckedFlag | DealBreakerVerdictRead, prefix: string) =>
    item.evidence.length > 0 && (
      <div className="pr-quotes">
        {item.evidence.map((passage, i) => {
          const key = quoteKey(prefix, i)
          return highlights.some((h) => h.key === key) ? (
            <button
              className="pr-quote"
              key={i}
              aria-pressed={active === key}
              onClick={() => show(key)}
            >
              “{passage}” ↗
            </button>
          ) : (
            <q key={i}>{passage}</q>
          )
        })}
      </div>
    )
  const verdicts = current?.deal_breaker_verdicts ?? []
  const violations = verdicts.filter((v) => v.verdict === 'violated')
  const clear = verdicts.filter((v) => v.verdict === 'clear')
  const unknown = current?.to_check ?? []
  const check = (v: DealBreakerVerdictRead) => (
    <div key={v.deal_breaker_id} className="pr-check">
      <strong>{v.explanation}</strong>
      <details>
        <summary>Deal Breaker wording</summary>
        {v.deal_breaker_text}
      </details>
      {evidence(v, 'verdict' + v.deal_breaker_id)}
    </div>
  )
  function flags(colour: 'red' | 'green', items: CheckedFlag[]) {
    if (!items.length) return null
    return (
      <section className={'pr-flags ' + colour}>
        <h3>
          {colour === 'red' ? 'Red' : 'Green'} flags <small>{items.length}</small>
        </h3>
        {items.map((flag, i) => (
          <details key={i} className="pr-flag">
            <summary>
              <span>{colour === 'red' ? '−' : '+'}</span>
              {flag.point}
              <small title="Supporting quotes">❞ {flag.evidence.length}</small>
            </summary>
            {evidence(flag, colour + i)}
          </details>
        ))}
      </section>
    )
  }
  const findings = current && (
    <>
      {unknown.length > 0 && (
        <section>
          <h3>To check · {unknown.length} unknown</h3>
          {unknown.map(check)}
        </section>
      )}
      {flags('red', current.red_flags)}
      {flags('green', current.green_flags)}
      {clear.length > 0 && (
        <details className="pr-fold">
          <summary>Clear Deal Breakers ({clear.length})</summary>
          {clear.map(check)}
        </details>
      )}
    </>
  )
  const controls = runs && !busy && (
    <details className="pr-controls">
      <summary>
        {p.waits_for
          ? 'Evaluate now'
          : retry
            ? 'Try again'
            : current
              ? 'Re-run Evaluation'
              : p.screened_in === false && !p.evaluate_anyway
                ? 'Evaluate anyway'
                : 'Evaluate'}
      </summary>
      <ModelPicker run={run} />
      <button
        className="pr-primary"
        onClick={() => {
          if (p.screened_in === false) patch({ evaluate_anyway: true, waits_for: null })
          else patch({ waits_for: null })

          setData((old) => ({
            ...old,
            runs: [
              {
                id: -Date.now(),
                status: 'queued',
                model_choice: run.choice,
                created_at: now(),
                outdated: null,
              } as EvaluationRead,
              ...(old.runs ?? []),
            ],
          }))
        }}
      >
        {p.waits_for
          ? 'Evaluate now'
          : retry
            ? 'Try again'
            : current
              ? 'Run the Evaluation again'
              : p.screened_in === false
                ? 'Evaluate anyway'
                : 'Evaluate'}
      </button>
    </details>
  )
  const decision = (
    <section className="pr-decision">
      <div className="pr-line">
        <h3>Evaluation</h3>
        {current && (
          <>
            <RecommendationBadge recommendation={current.recommendation!} />
            <ScoreBadge score={current.score!} />
          </>
        )}
        {controls}
      </div>
      {p.evaluate_anyway && (
        <p className="pr-detail">Screened out · Sent on with “Evaluate anyway”.</p>
      )}
      {!runs && <p role="alert">Could not load the posting’s Evaluations.</p>}
      {busy ? (
        <p role="status">
          {latest?.status === 'running' ? 'Evaluating…' : 'Evaluation queued'} · Simulated. Reset to
          try again.
        </p>
      ) : p.waits_for ? (
        <p>Waiting for {p.waits_for}. You can evaluate now to bypass the wait.</p>
      ) : latest?.stuck ? (
        <p role="alert">Evaluation stuck. Try again to replace it.</p>
      ) : latest?.status === 'failed' ? (
        <p role="alert">Evaluation failed. {latest.failure?.reason}</p>
      ) : (
        runs && !current && <p>No Evaluation yet.</p>
      )}
      {current && (
        <>
          {latest !== current && <small>Last completed {age(current.created_at)}</small>}
          {current.outdated && (
            <p className="pr-warning">
              Outdated · {p.triage ? 'Edited since triage. ' : ''}The posting changed. Quotes refer
              to the earlier text and can’t be highlighted.
            </p>
          )}
          {violations.length > 0 && (
            <div className="pr-violation">
              <b>
                {current.disqualified_but_recommended
                  ? 'Disqualified but recommended'
                  : 'Deal Breaker violated'}
              </b>
              {current.disqualified_but_recommended && (
                <> · Model suggested {current.llm_recommendation}, saved as skip.</>
              )}
              {violations.map(check)}
            </div>
          )}
          <p>{current.summary}</p>
        </>
      )}
    </section>
  )
  const history = runs && runs.length > 0 && (
    <details className="pr-fold">
      <summary>Evaluation history ({runs.length})</summary>
      {runs.map((r) => (
        <section className="pr-run" key={r.id}>
          <div className="pr-line">
            <strong>{age(r.created_at)}</strong>
            {r.status === 'done' ? (
              <>
                <RecommendationBadge recommendation={r.recommendation!} />
                <ScoreBadge score={r.score!} />
              </>
            ) : (
              r.status
            )}
            {r.outdated && <Badge tone="warn">Outdated</Badge>}
          </div>
          {r.failure?.reason}
          <div>
            {madeWith(r)} · Prompt {r.prompt_version ?? '–'}
          </div>
          <small>
            {r.outdated === null
              ? 'Input versions not recorded'
              : [
                  ['Career Profile', r.career_profile_version_number],
                  ['Preferences', r.preferences_version_number],
                  ['Deal Breakers', r.deal_breaker_set_version_number],
                ]
                  .map(([label, n]) => label + ' ' + (n === null ? 'none' : 'v' + n))
                  .join(' · ')}
          </small>
        </section>
      ))}
    </details>
  )
  const ranges = p.extracted_fields?.salary_ranges ?? []
  const first = ranges[0]
  const salary =
    first &&
    [first.minimum, first.maximum]
      .filter((n) => n !== null)
      .map((n) =>
        first.currency === 'USD'
          ? '$' + n.toLocaleString()
          : n.toLocaleString() + ' ' + first.currency,
      )
      .join(' – ')
  const identity = (
    <div className="pr-id">
      <div className="pr-company">
        <span aria-hidden="true">{p.company.slice(0, 1)}</span>
        {field('company')}
        {p.closed_at && <Badge tone="warn">Closed {age(p.closed_at)}</Badge>}
      </div>
      <h2>{field('title')}</h2>
      <div className="pr-meta">
        {p.location_text && <span>{field('location_text')}</span>}
        {p.workplace_type &&
          !p.location_text
            ?.toLowerCase()
            .includes(WORKPLACE_TYPES[p.workplace_type].toLowerCase()) && (
            <span>{WORKPLACE_TYPES[p.workplace_type]}</span>
          )}
        <strong>
          {salary
            ? (first.minimum === null ? 'Up to ' : first.maximum === null ? 'From ' : '') +
              salary +
              ' / ' +
              first.period +
              (ranges.length > 1 ? ' + ' + (ranges.length - 1) + ' more' : '')
            : p.extracted_fields
              ? 'Salary not stated'
              : 'Salary not extracted'}
        </strong>
      </div>
    </div>
  )
  const actions = (
    <div className="pr-actions">
      <div className="segmented" role="group" aria-label="Triage">
        {(Object.keys(TRIAGE_LABELS) as (keyof typeof TRIAGE_LABELS)[]).map((value) => (
          <button
            key={value}
            className={'triage ' + value}
            aria-pressed={p.triage?.value === value}
            disabled={!!p.application}
            onClick={() => patch({ triage: { ...interested, value } })}
          >
            {TRIAGE_LABELS[value]}
          </button>
        ))}
      </div>
      {p.application ? (
        <div>
          {p.application.id > 0 ? (
            <a href={'#/applications/' + p.application.id}>Your Application</a>
          ) : (
            <button onClick={() => setDialog('application')}>Your Application</button>
          )}{' '}
          <ApplicationStateBadge state={p.application.state} />
        </div>
      ) : (
        <button
          className="pr-primary"
          onClick={() => {
            patch({ application: { id: -1, state: 'preparing' }, triage: interested })
            setDialog('application')
          }}
        >
          Start application
        </button>
      )}
      {p.application && <small>Interested is locked while you have an Application.</small>}
    </div>
  )
  const notebook = (
    <section className="pr-notes">
      {notes.map((note) => (
        <div className="pr-run" key={note.id}>
          <small>{new Date(note.created_at).toLocaleString()}</small>
          <div className="description">{note.text}</div>
          <button
            onClick={() => {
              if (confirm('Delete this note?\n\n' + note.text))
                setData((old) => ({ ...old, notes: notes.filter((n) => n.id !== note.id) }))
            }}
          >
            Delete
          </button>
        </div>
      ))}
      <form
        onSubmit={(e) => {
          e.preventDefault()
          setData((old) => ({
            ...old,
            notes: [
              {
                id: -Date.now(),
                created_at: now(),
                job_posting_id: p.id,
                application_id: null,
                text: draft,
              },
              ...notes,
            ],
          }))
          setDraft('')
        }}
      >
        <label>
          New note on the posting
          <textarea
            rows={3}
            placeholder="Interview rounds, contacts, impressions"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
        </label>
        <button type="submit" disabled={!draft.trim()}>
          Add note
        </button>
      </form>
    </section>
  )
  const source = (
    <>
      <div className="description">{field('description') || 'No description provided.'}</div>
      {p.pasted_text !== null && (
        <details>
          <summary>Everything you pasted</summary>
          <div className="description">{p.pasted_text}</div>
        </details>
      )}
    </>
  )
  const parts = {
    evaluated: !!current,
    manual: p.source === 'manual',
    identity,
    actions,
    decision,
    history,
    findings,
    notebook,
    source,
    count: notes.length,
    returning: !!p.triage,
    facts: p.extracted_fields ? (
      <ExtractedFacts facts={p.extracted_fields} />
    ) : (
      <p>No facts extracted yet.</p>
    ),
    screening: <ScreeningPanel p={p} screen={screen} />,
    outcome: <Outcome p={p} />,
    reader: (
      <Reader active={active} clear={() => setActive(null)} label={chosen?.label}>
        {source}
      </Reader>
    ),
  }
  const Variant = { A: VariantA, B: VariantB, C: VariantC }[layout]
  return (
    <article className={'proto pr-' + layout}>
      <div className="pr-top">
        <a href="#/">‹ Job Postings</a>
        <span>
          Added {age(p.created_at)}
          {p.ats_published_at && ' · Published ' + age(p.ats_published_at)}
        </span>
        {p.url && (
          <a target="_blank" rel="noreferrer" href={p.url}>
            Original posting ↗
          </a>
        )}
        <button
          title="Close when the role is filled or the posting is gone"
          onClick={() => patch({ closed_at: p.closed_at ? null : now() })}
        >
          {p.closed_at ? 'Reopen' : 'Close posting'}
        </button>
      </div>
      <Variant {...parts} />
      {dialog && (
        <Modal
          close={() => {
            setDialog(null)
            setActive(null)
          }}
        >
          {dialog === 'application' ? (
            <>
              <h2>Your Application</h2>
              {p.title} · {p.company}
              <p>
                <ApplicationStateBadge state={p.application!.state} /> · Simulated application
              </p>
              <button
                onClick={() => {
                  patch({ application: null })
                  setDialog(null)
                }}
              >
                Remove simulated application
              </button>
            </>
          ) : (
            chosen && (
              <>
                <h3>{chosen.label}</h3>
                <blockquote>
                  {p[chosen.match.field]?.slice(chosen.match.start, chosen.match.end)}
                </blockquote>
                <div className="pr-context description">{field(chosen.match.field)}</div>
              </>
            )
          )}
        </Modal>
      )}
      <PrototypeSwitcher
        id={p.id}
        layout={layout}
        change={(l: Layout) => {
          setActive(null)
          setLayout(l)
        }}
      />
    </article>
  )
}

type Parts = {
  evaluated: boolean
  manual: boolean
  identity: ReactNode
  actions: ReactNode
  decision: ReactNode
  history: ReactNode
  findings: ReactNode
  notebook: ReactNode
  source: ReactNode
  count: number
  returning: boolean
  facts: ReactNode
  screening: ReactNode
  outcome: ReactNode
  reader: ReactNode
}

function Tabs({ panes, start }: { panes: Record<string, ReactNode>; start: string }) {
  const names = Object.keys(panes)
  const [selected, select] = useState(names.indexOf(start))
  return (
    <>
      <div className="pr-tabs">
        {names.map((name, i) => (
          <button key={name} aria-pressed={selected === i} onClick={() => select(i)}>
            {name}
          </button>
        ))}
      </div>
      <div className="pr-pane">{Object.values(panes)[selected]}</div>
    </>
  )
}

export function VariantA(v: Parts) {
  const notes = 'Notes (' + v.count + ')'
  const [narrow] = useState(() => window.matchMedia('(max-width: 1050px)'))
  const [mobile, setMobile] = useState(narrow.matches)
  useEffect(() => {
    const resize = () => setMobile(narrow.matches)
    narrow.addEventListener('change', resize)
    return () => narrow.removeEventListener('change', resize)
  }, [narrow])
  const tabs = (
    <Tabs
      key={String(mobile)}
      start={v.returning ? notes : v.evaluated ? 'Evidence' : mobile ? 'Description' : notes}
      panes={{
        ...(v.evaluated
          ? {
              Evidence: (
                <>
                  {v.findings}
                  {v.history}
                </>
              ),
            }
          : {}),
        ...(mobile ? { Description: v.source } : {}),
        Facts: v.facts,
        [notes]: v.notebook,
      }}
    />
  )
  return (
    <>
      <header className="pr-head">
        {v.identity}
        {v.actions}
      </header>
      <div className="pr-compare">
        <section>
          {v.decision}
          {(!v.evaluated || mobile) && v.screening}
          {!v.evaluated && v.history}
          {tabs}
        </section>
        {!mobile && (
          <div className="pr-side">
            {v.evaluated && v.screening}
            {v.reader}
          </div>
        )}
      </div>
    </>
  )
}

export function VariantB(v: Parts) {
  const notes = 'Notes (' + v.count + ')'
  return (
    <div className="pr-brief">
      {v.identity}
      <div className="pr-strip">
        {v.actions}
        {v.outcome}
      </div>
      {v.decision}
      <Tabs
        start={v.returning ? notes : v.evaluated || v.manual ? 'Review' : 'Screening'}
        panes={{
          Review: (
            <>
              {v.findings || <p>No findings yet.</p>}
              {v.history}
            </>
          ),
          Screening: v.screening,
          Description: v.source,
          Facts: v.facts,
          [notes]: v.notebook,
        }}
      />
    </div>
  )
}

export function VariantC(v: Parts) {
  return (
    <div className="pr-reading">
      <div>{v.identity}</div>
      <aside>
        {v.actions}
        {v.decision}
        <details className="pr-fold" open={v.returning}>
          <summary>Notes ({v.count})</summary>
          {v.notebook}
        </details>
        <details className="pr-fold">
          <summary>Screening {v.outcome}</summary>
          {v.screening}
        </details>
        <details className="pr-fold">
          <summary>Facts</summary>
          {v.facts}
        </details>
        {v.findings && (
          <details className="pr-fold">
            <summary>Flags & Deal Breakers</summary>
            {v.findings}
          </details>
        )}
        {v.history}
      </aside>
      {v.reader}
    </div>
  )
}

function Reader({
  active,
  clear,
  label,
  children,
}: {
  active: string | null
  clear: () => void
  label?: string
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!active || !ref.current) return
    const container = ref.current
    const mark = container.querySelector('mark.active')
    if (!mark) return
    container.scrollTop +=
      mark.getBoundingClientRect().top -
      container.getBoundingClientRect().top -
      container.clientHeight / 3
    // Keep the selected quote and the highlighted line above the floating controls.
    const quote = document.querySelector('.pr-quote[aria-pressed=true]')?.getBoundingClientRect()
    const bottom = mark.getBoundingClientRect().bottom
    if (bottom > innerHeight - 105)
      window.scrollBy(
        0,
        Math.min(bottom - innerHeight + 125, Math.max(0, (quote?.top ?? bottom) - 45)),
      )
    if (quote && quote.bottom > innerHeight - 95 && bottom < innerHeight - 105)
      window.scrollBy(0, quote.bottom - innerHeight + 140)
  }, [active])
  return (
    <section className="pr-reader">
      <div className="pr-line">
        <h3>Description</h3>
        {active && <button onClick={clear}>Clear selection ×</button>}
      </div>
      {label && <div className="pr-selection">{label}</div>}
      <div className="pr-text" ref={ref}>
        {children}
      </div>
    </section>
  )
}

function Modal({ children, close }: { children: ReactNode; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current!.showModal()
    ref.current!.querySelector('mark.active')?.scrollIntoView({ block: 'center' })
  }, [])
  return (
    <dialog
      className="overlay pr-modal"
      ref={ref}
      onClose={close}
      onClick={(e) => {
        if (e.target === ref.current) close()
      }}
    >
      <div className="overlay-body">
        <button className="overlay-close" aria-label="Close" onClick={close}>
          ×
        </button>
        {children}
      </div>
    </dialog>
  )
}
