import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { getActivityOptions, listEndedRunsOptions } from '../api/@tanstack/react-query.gen'
import type { ActivityRead, ListEndedRunsData, StageRead, StageStep } from '../api/types.gen'
import { Loading } from '../Waiting'
import { Ago } from './Ago'
import { EtlDetails } from './EtlDetails'
import { HeldLine, SwitchedOffLine } from './HeldLine'
import { EndedRuns, RunningNow, UpNext } from './RunLists'
import { heldBy, StageCards, switchedOff } from './StageCards'
import { type Card, LOOKS, n, RUN_STEPS, STATES } from './words'

const REFRESH_MS = 10_000

// How many more ended runs each "Show more" shows
const ENDED_SHOWN = 20

/** What the app is doing by itself: whether it works, what is to do at each stage, what holds it,
 * what runs and is next, and what ended. Changes nothing, but for trying a refused account again. */
export function ActivityPage() {
  const activity = useQuery({ ...getActivityOptions(), refetchInterval: REFRESH_MS })
  return (
    <section className="activity">
      <h2>Activity</h2>
      {activity.isPending && <Loading />}
      {activity.isError && (
        <p role="alert">
          {activity.data
            ? 'Could not refresh: this is how it last was. Trying again by itself.'
            : 'Could not load the activity. Trying again by itself.'}
        </p>
      )}
      {activity.data && <Shown activity={activity.data} />}
    </section>
  )
}

function Shown({ activity }: { activity: ActivityRead }) {
  const [picked, setPicked] = useState<Card | null>(null)
  const { tone, headline } = STATES[activity.state]
  return (
    <>
      <div className="activity-status">
        <strong className={`is-${tone}`}>{headline}</strong>
        <Facts activity={activity} />
      </div>
      <StageCards
        activity={activity}
        picked={picked}
        onPick={(card) => setPicked(card === picked ? null : card)}
      />
      {picked === 'discovery' || picked === 'pulls' ? (
        <EtlDetails activity={activity} stage={picked} />
      ) : (
        // Keyed so that each stage starts from its own first ended runs, unfiltered
        <Work
          key={picked ?? 'all'}
          activity={activity}
          step={picked}
          onAll={() => setPicked(null)}
        />
      )}
      <Definitions />
    </>
  )
}

/** The facts behind the sentence; what is wrong in red. */
function Facts({ activity }: { activity: ActivityRead }) {
  const { as_of: asOf, worker, looks } = activity
  return (
    <ul className="activity-facts">
      <li className={worker.running ? undefined : 'is-bad'}>
        Worker{' '}
        {worker.last_heartbeat ? (
          <>
            last seen <Ago asOf={asOf} time={worker.last_heartbeat} />
          </>
        ) : (
          'not started'
        )}
      </li>
      {worker.running && (
        <li>
          {n(worker.busy)} of {n(worker.slots)} slots busy
        </li>
      )}
      {looks.map((look) => (
        <li key={look.look} className={look.late ? 'is-bad' : undefined}>
          {LOOKS[look.look]}{' '}
          {look.last_ran_at ? <Ago asOf={asOf} time={look.last_ran_at} /> : 'never ran'}
        </li>
      ))}
    </ul>
  )
}

/** Under the stages: the picked one's work, or all of it. */
function Work({
  activity,
  step,
  onAll,
}: {
  activity: ActivityRead
  step: StageStep | null
  onAll: () => void
}) {
  const stage = activity.stages.find((each) => each.step === step)
  const line = activity.lines.find((each) => each.step === step)
  const waits = stage ? heldBy(stage, activity.waits) : activity.waits
  const off = switchedOff(stage ? [stage] : activity.stages)
  return (
    <>
      <div className="activity-head">
        <h3>{step ? RUN_STEPS[step] : 'All work'}</h3>
        {step && (
          <button type="button" onClick={onAll}>
            Show all work
          </button>
        )}
      </div>
      {stage && <Split stage={stage} />}
      {waits.map((wait) => (
        <HeldLine key={wait.id} wait={wait} asOf={activity.as_of} />
      ))}
      {off.map((each) => (
        <SwitchedOffLine key={each} off={each} stages={activity.stages} at={step} />
      ))}
      <div className="activity-work">
        <div>
          <h4>Running now</h4>
          <RunningNow
            activity={activity}
            runs={activity.running.filter((run) => step === null || run.step === step)}
          />
          <h4>Up next</h4>
          {line && <UpNext activity={activity} line={line} />}
        </div>
        <RecentlyEnded asOf={activity.as_of} step={step} />
      </div>
    </>
  )
}

/** The picked stage's counts, those of First Runs apart from the ongoing rest. */
function Split({ stage }: { stage: StageRead }) {
  const parts = [
    ['First Runs', stage.first_runs],
    ['Ongoing', stage.ongoing],
  ] as const
  return (
    <p className="stage-split">
      {parts.map(([name, counts]) => (
        <span key={name}>
          <strong>{name}</strong> {n(counts.due)} due, {n(counts.queued)} queued,{' '}
          {n(counts.running)} running, {n(counts.waiting)} waiting. In 24 h {n(counts.done)} done,{' '}
          {n(counts.failed)} failed, {n(counts.skipped)} skipped.
        </span>
      ))}
    </p>
  )
}

type Filters = Pick<NonNullable<ListEndedRunsData['query']>, 'step' | 'status' | 'started_by'>

/** The runs that ended, of one step or as filtered: the last ones, and as many more as asked. */
function RecentlyEnded({ asOf, step }: { asOf: string; step: StageStep | null }) {
  const [filters, setFilters] = useState<Filters>({ step })
  const [limit, setLimit] = useState(ENDED_SHOWN)
  const ended = useQuery({
    ...listEndedRunsOptions({ query: { ...filters, limit } }),
    refetchInterval: REFRESH_MS,
    placeholderData: keepPreviousData,
  })
  const change = (changes: Filters) => {
    setFilters({ ...filters, ...changes })
    setLimit(ENDED_SHOWN)
  }
  return (
    <div>
      <div className="activity-head">
        <h4>Recently ended</h4>
        <FilterBar filters={filters} onChange={change} withStep={step === null} />
      </div>
      {ended.isPending && <Loading />}
      {ended.isError && (
        <p role="alert">Could not load what ended last. Trying again by itself.</p>
      )}
      {ended.data && <EndedRuns runs={ended.data.items} asOf={asOf} withStep={step === null} />}
      {ended.data?.more && (
        <button
          type="button"
          disabled={ended.isPlaceholderData}
          onClick={() => setLimit(limit + ENDED_SHOWN)}
        >
          Show more
        </button>
      )}
    </div>
  )
}

function FilterBar({
  filters,
  onChange,
  withStep,
}: {
  filters: Filters
  onChange: (changes: Filters) => void
  withStep: boolean
}) {
  return (
    <div className="activity-filters">
      {withStep && (
        <select
          aria-label="Step"
          value={filters.step ?? ''}
          onChange={(e) => onChange({ step: (e.target.value || null) as Filters['step'] })}
        >
          <option value="">Every step</option>
          {Object.entries(RUN_STEPS).map(([step, name]) => (
            <option key={step} value={step}>
              {name}
            </option>
          ))}
        </select>
      )}
      <select
        aria-label="Result"
        value={filters.status ?? ''}
        onChange={(e) => onChange({ status: (e.target.value || null) as Filters['status'] })}
      >
        <option value="">Done and failed</option>
        <option value="done">Done</option>
        <option value="failed">Failed</option>
        <option value="skipped">Skipped</option>
      </select>
      <select
        aria-label="Started by"
        value={filters.started_by ?? ''}
        onChange={(e) =>
          onChange({ started_by: (e.target.value || null) as Filters['started_by'] })
        }
      >
        <option value="">Started by anyone</option>
        <option value="app">Started by the app</option>
        <option value="user">Started by you</option>
      </select>
    </div>
  )
}

const DEFINITIONS: [string, string][] = [
  [
    'Due',
    'Needs the step and has no run yet. The app looks for due work every minute, and has at most 200 Screenings under way for First Runs and 200 for the rest, so a big First Run stays due for hours. A board check is due when Discovery found a company whose board has not been checked yet: that comes with the next pull that can read the board. What a stage switched off in Settings holds stays due.',
  ],
  ['Queued', 'Has a run in line for a worker slot, or between two tries.'],
  ['Running', 'Calling the model now.'],
  ['Waiting', 'Held off the queue until what holds it is released.'],
  [
    'Done, Failed, Skipped',
    'Runs that ended in the last 24 hours. A posting tried twice counts twice. Skipped: no longer wanted when its turn came, or its stage was switched off, which leaves the posting due.',
  ],
  [
    'First Runs',
    'Automatic work on what each ATS’s First Run brought in, paid from the First Run Budget. Everything else, with all you start yourself, is ongoing.',
  ],
]

function Definitions() {
  return (
    <details className="activity-definitions">
      <summary>What the numbers count</summary>
      <dl className="facts">
        {DEFINITIONS.map(([term, text]) => (
          <div key={term}>
            <dt>{term}</dt>
            <dd>{text}</dd>
          </div>
        ))}
      </dl>
    </details>
  )
}
