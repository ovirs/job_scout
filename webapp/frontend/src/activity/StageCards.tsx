import type {
  ActivityRead,
  StageCountsRead,
  StageRead,
  SwitchedOffRead,
  WaitRead,
} from '../api/types.gen'
import { SWITCH_NAMES } from '../settings/switches'
import { Ago } from './Ago'
import { waitHeadline } from './HeldLine'
import { type Card, n, RUN_STEPS, todo } from './words'

/** The stages a posting passes through, left to right: what is to do at each, what holds it and
 * what ended. Picking one narrows everything under them to it. */
export function StageCards({
  activity,
  picked,
  onPick,
}: {
  activity: ActivityRead
  picked: Card | null
  onPick: (card: Card) => void
}) {
  const { as_of: asOf, etl } = activity
  const { discovery, pulls } = etl
  return (
    <ol className="stage-cards">
      <EtlCard
        name="Discovery"
        count={discovery?.companies_added ?? 0}
        unit="companies added"
        endedAt={discovery?.ended_at}
        failed={discovery?.failed ?? 0}
        of={discovery?.search_runs}
        overdue={etl.overdue}
        asOf={asOf}
        none="Has not run yet"
        pressed={picked === 'discovery'}
        onClick={() => onPick('discovery')}
      />
      <EtlCard
        name="Board pulls"
        count={pulls?.ok ?? 0}
        unit="boards pulled"
        endedAt={pulls?.ended_at}
        failed={pulls?.failed ?? 0}
        overdue={etl.overdue}
        asOf={asOf}
        none="None yet"
        pressed={picked === 'pulls'}
        onClick={() => onPick('pulls')}
      />
      {activity.stages.map((stage) => (
        <StageCard
          key={stage.step}
          stage={stage}
          waits={activity.waits}
          allOff={activity.switched_off}
          live={activity.worker.running}
          pressed={picked === stage.step}
          onClick={() => onPick(stage.step)}
        />
      ))}
    </ol>
  )
}

/** What the ETL last did at its stage. */
function EtlCard(props: {
  name: string
  count: number
  unit: string
  endedAt: string | undefined // undefined when it never ran
  failed: number
  of?: number
  overdue: boolean
  asOf: string
  none: string
  pressed: boolean
  onClick: () => void
}) {
  const { overdue, endedAt } = props
  return (
    <li>
      <button
        type="button"
        className={`stage-card etl${overdue ? ' overdue' : ''}`}
        aria-pressed={props.pressed}
        onClick={props.onClick}
      >
        <span className="stage-name">{props.name}</span>
        {endedAt ? (
          <>
            <span className="stage-count">
              {n(props.count)} <small>{props.unit}</small>
            </span>
            <span className="stage-foot">
              <span className={overdue ? 'is-bad' : undefined}>
                <Ago asOf={props.asOf} time={endedAt} />
                {overdue && ', overdue'}
              </span>
              <Failures count={props.failed} of={props.of} />
            </span>
          </>
        ) : (
          <span className="stage-foot">
            {props.none}
            {overdue && <span className="is-bad">Overdue</span>}
          </span>
        )}
      </button>
    </li>
  )
}

function StageCard({
  stage,
  waits,
  allOff,
  live,
  pressed,
  onClick,
}: {
  stage: StageRead
  waits: WaitRead[]
  allOff: SwitchedOffRead[]
  live: boolean // whether the worker is there to run what runs
  pressed: boolean
  onClick: () => void
}) {
  const sum = (count: (counts: StageCountsRead) => number) =>
    count(stage.first_runs) + count(stage.ongoing)
  const left = sum(todo)
  const running = sum((counts) => counts.running)
  const held = heldBy(stage, waits)
  const off = switchedOff(stage, allOff)
  return (
    <li>
      <button
        type="button"
        className={`stage-card${held.length + off.length > 0 ? ' held' : ''}`}
        aria-pressed={pressed}
        onClick={onClick}
      >
        <span className="stage-name">
          {RUN_STEPS[stage.step]}
          {running > 0 && live && <i className="stage-live" title="Running" />}
        </span>
        <span className={`stage-count${left === 0 ? ' zero' : ''}`}>
          {n(left)} <small>to do</small>
        </span>
        <span className="stage-parts">
          {(['running', 'queued', 'waiting', 'due'] as const).map((part) => {
            const count = sum((counts) => counts[part])
            return (
              count > 0 && (
                <span key={part} className={part === 'waiting' ? 'is-warn' : undefined}>
                  {n(count)} {part}
                </span>
              )
            )
          })}
          {held.map((wait) => (
            <span key={wait.id} className="stage-held">
              Held: {waitHeadline(wait)}
            </span>
          ))}
          {off.map(({ stage: each }) => (
            <span key={each} className="stage-held">
              Held: {each !== stage.step && `${SWITCH_NAMES[each]} is `}switched off in Settings
            </span>
          ))}
        </span>
        <span className="stage-foot">
          <span>{n(sum((counts) => counts.done))} done in 24 h</span>
          <Failures count={sum((counts) => counts.failed)} />
        </span>
      </button>
    </li>
  )
}

/** The waits that hold what is to do at this stage, for First Runs or not. */
export function heldBy(stage: StageRead, waits: WaitRead[]): WaitRead[] {
  const ids = [...stage.first_runs.held_by, ...stage.ongoing.held_by]
  return waits.filter((wait) => ids.includes(wait.id))
}

/** The stages switched off that hold what is to do at this stage, for First Runs or not. */
export function switchedOff(stage: StageRead, off: SwitchedOffRead[]): SwitchedOffRead[] {
  const holding = [...stage.first_runs.switched_off, ...stage.ongoing.switched_off]
  return off.filter((each) => holding.includes(each.stage))
}

function Failures({ count, of }: { count: number; of?: number }) {
  if (count === 0) return <span>None failed</span>
  return (
    <span className="is-bad">
      {n(count)}
      {of !== undefined && ` of ${n(of)}`} failed
    </span>
  )
}
