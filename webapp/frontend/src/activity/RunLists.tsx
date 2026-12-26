import type {
  ActivityRead,
  EndedRunRead,
  LineRead,
  QueuedRunRead,
  RunningRunRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { costText } from '../ModelPrices'
import { Ago } from './Ago'
import { length, n, RUN_STEPS, secondsBetween } from './words'

/** Any run, whether in line, running or ended. */
type RunRead = QueuedRunRead | RunningRunRead | EndedRunRead

const runKey = (run: RunRead) => `${run.step}-${run.id}`

const model = (run: RunRead) => [run.model, run.effort].filter(Boolean).join(', ')

/** Which try it is, once it is not the first. */
const tryText = (attempt: number | null, tries: number) =>
  attempt !== null && attempt > 1 ? `try ${attempt} of ${tries}` : null

/** What the run is about, and where that is read. */
function Subject({ run }: { run: RunRead }) {
  return (
    <span className="run-subject">
      <a href={subjectHref(run)}>{run.title ?? 'Pasted posting'}</a>
      {run.company && <span> {run.company}</span>}
    </span>
  )
}

function subjectHref(run: RunRead): string {
  if (run.job_posting_id !== null) return `#/job-postings/${run.job_posting_id}`
  if (run.step === 'clipping') return `#/clippings/${run.id}`
  if (run.watchlist_entry_id !== null) return `#/watchlist?company=${run.watchlist_entry_id}`
  return '#/screening-rules'
}

function StartedBy({ run }: { run: RunRead }) {
  return run.automatic ? <span className="hint">App</span> : <Badge tone="accent">You</Badge>
}

/** What calls the model now; with the worker gone, what it was at when it stopped. */
export function RunningNow({ activity, runs }: { activity: ActivityRead; runs: RunningRunRead[] }) {
  if (runs.length === 0) return <p className="hint">Nothing is running.</p>
  const live = activity.worker.running
  return (
    <ul className="rows run-queue">
      {runs.map((run) => {
        const time = length(secondsBetween(run.started_at, activity.as_of))
        const tried = tryText(run.attempt, activity.max_attempts)
        return (
          <li key={runKey(run)}>
            <Subject run={run} />
            <span className="run-meta">
              {RUN_STEPS[run.step]} · {model(run) && `${model(run)} · `}
              <StartedBy run={run} />
            </span>
            <span className={`run-when${live ? '' : ' is-bad'}`}>
              {live ? time : `cut off, started ${time} ago`}
              {tried && <small>{tried}</small>}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

/** What is in line, in the queue's order; first, apart, what is put off or between two tries. */
export function UpNext({ activity, line }: { activity: ActivityRead; line: LineRead }) {
  if (line.next_total + line.later_total === 0) {
    return <p className="hint">Nothing is in line.</p>
  }
  const tried = (run: QueuedRunRead) => tryText(run.attempt, activity.max_attempts)
  const about = (run: QueuedRunRead) => (
    <>
      <Subject run={run} />
      <span className="run-meta">
        {RUN_STEPS[run.step]} · <StartedBy run={run} />
      </span>
    </>
  )
  return (
    <>
      {line.later.length > 0 && (
        <ul className="rows run-queue" aria-label="Between two tries or put off">
          {line.later.map((run) => (
            <li key={runKey(run)}>
              {about(run)}
              <span className="run-when is-warn">
                {run.starts_at && `in ${length(secondsBetween(activity.as_of, run.starts_at))}`}
                <small>{tried(run) ?? 'put off'}</small>
              </span>
            </li>
          ))}
        </ul>
      )}
      {line.later_total > line.later.length && (
        <p className="hint">
          and {n(line.later_total - line.later.length)} more put off or between two tries
        </p>
      )}
      {line.next.length > 0 && (
        <ol className="rows run-queue" aria-label="Up next">
          {line.next.map((run) => (
            <li key={runKey(run)}>
              {about(run)}
              {tried(run) && <span className="run-when hint">{tried(run)}</span>}
            </li>
          ))}
        </ol>
      )}
      {line.next_total > line.next.length && (
        <p className="hint">and {n(line.next_total - line.next.length)} more in line</p>
      )}
    </>
  )
}

/** The runs that ended: what each came to, on what model, and what it took. */
export function EndedRuns({
  runs,
  asOf,
  withStep,
}: {
  runs: EndedRunRead[]
  asOf: string
  withStep: boolean
}) {
  if (runs.length === 0) return <p className="hint">No run matches.</p>
  return (
    <ul className={`rows ended-runs${withStep ? '' : ' of-one-step'}`} aria-label="Recently ended">
      {runs.map((run) => (
        <li key={runKey(run)}>
          <Subject run={run} />
          {withStep && <span className="run-step">{RUN_STEPS[run.step]}</span>}
          <Result run={run} />
          <span className="run-model hint">{model(run)}</span>
          <span className="run-number" title="Duration">
            {run.seconds === null ? '–' : length(run.seconds)}
          </span>
          <span className="run-number" title="Cost">
            {run.cost === null ? '–' : costText({ cost: run.cost, unknown_cost_calls: 0 })}
          </span>
          <span className="run-ended">
            {!run.automatic && <StartedBy run={run} />} <Ago asOf={asOf} time={run.finished_at} />
          </span>
        </li>
      ))}
    </ul>
  )
}

function Result({ run }: { run: EndedRunRead }) {
  if (run.status === 'failed') {
    const reason = run.failure?.reason ?? ''
    return (
      <span className="run-result is-bad" title={reason}>
        <strong>Failed.</strong> {reason}
      </span>
    )
  }
  if (run.status === 'skipped') {
    return <span className="run-result hint">Skipped, no longer wanted</span>
  }
  return (
    <span
      className={`run-result${run.outcome?.good ? ' is-good' : ''}`}
      title={run.outcome?.text}
    >
      {run.outcome?.text}
    </span>
  )
}
