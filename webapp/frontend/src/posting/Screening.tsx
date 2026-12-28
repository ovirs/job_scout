import type {
  JobPostingDetailRead,
  PostingThresholdsBody,
  ScreeningQuestion,
  ScreeningRunRead,
  ScreeningScores,
} from '../api/types.gen'
import { Badge, type Tone } from '../Badge'
import { QUESTIONS } from '../ScreeningScoreBadge'
import { Loading } from '../Waiting'
import { When } from './EvaluationHistory'
import { Fold } from './Fold'
import { Stale } from './Stale'
import { needsText, passes, scoreText } from './scores'

/** How the posting was screened: what it came to and its scores against today's thresholds, all
 * from the posting as it was read at one moment, and every run as it was recorded. */
export function Screening({
  posting,
  runs,
  stale,
}: {
  posting: JobPostingDetailRead
  // The latest first; undefined while they load, null when they could not be loaded
  runs: ScreeningRunRead[] | null | undefined
  stale: { posting: boolean; screenings: boolean } // what could not be refreshed since
}) {
  const outcome = outcomeOf(posting)
  return (
    <Fold
      title="Screening"
      glance={
        <span className="badges">
          <Badge tone={outcome.tone} dot>
            {outcome.label}
          </Badge>
          {posting.screening_today.outdated && <Badge tone="warn">Outdated</Badge>}
          {posting.evaluate_anyway && <Badge>Evaluate anyway</Badge>}
        </span>
      }
    >
      {stale.posting && <Stale what="its Screening and today's thresholds" />}
      <p>{outcome.why}</p>
      {posting.evaluate_anyway && (
        <p>You sent it on with Evaluate anyway, which holds whatever its Screening.</p>
      )}
      {posting.screening_scores && (
        <LatestScores posting={posting} scores={posting.screening_scores} />
      )}
      {stale.screenings && <Stale what="the Screening history" />}
      {runs === undefined && <Loading label="Loading the Screening history…" />}
      {runs === null && <p role="alert">Could not load the Screening history.</p>}
      {runs && runs.length > 0 && <History runs={runs} />}
    </Fold>
  )
}

type Outcome = { label: string; tone: Tone; why: string }

/** Whether today's thresholds say anything of the posting's scores: never of another model's. */
function areComparable({ screening_today: today }: JobPostingDetailRead): boolean {
  return today.scores_model === today.model
}

function outcomeOf(posting: JobPostingDetailRead): Outcome {
  if (posting.source === 'manual') {
    return {
      label: 'Manual Entry',
      tone: 'neutral',
      why: 'You added this posting yourself, so it is never screened.',
    }
  }
  if (posting.focus_check_due) {
    return {
      label: 'Focus check pending',
      tone: 'accent',
      why:
        'Its title and location pass, but it was not asked about the Focuses of its Target ' +
        'Title yet. It stays screened out until one fits.',
    }
  }
  if (posting.screened_in === null) return unscreened(posting)
  if (posting.screened_in) {
    return { label: 'Screened in', tone: 'good', why: 'It passed its Screening.' }
  }
  // The questions failed are by today's thresholds: they say nothing of outdated scores
  const passedAll =
    areComparable(posting) &&
    !posting.screening_today.outdated &&
    posting.screening_failed.length === 0
  if (passedAll && posting.description.trim() === '') {
    return {
      label: 'No description',
      tone: 'warn',
      why:
        'Its title and location pass, but there is no description yet to check a Focus ' +
        'against. It stays screened out until there is.',
    }
  }
  return {
    label: 'Screened out',
    tone: 'warn',
    why: 'It did not pass its Screening.',
  }
}

/** Of a Pipeline posting with no Screening yet. */
function unscreened(posting: JobPostingDetailRead): Outcome {
  const status = posting.screening_today.latest_status
  if (posting.waits_for === 'screening' || status === 'waiting') {
    return {
      label: 'Waiting',
      tone: 'accent',
      why: 'Its Screening waits: the notice at the top of the page says why.',
    }
  }
  if (status === 'queued' || status === 'running') {
    return { label: 'Under way', tone: 'accent', why: 'It is being screened for the first time.' }
  }
  if (status === 'failed') {
    return { label: 'Failed', tone: 'bad', why: 'Its Screening failed, so it has no scores.' }
  }
  return { label: 'Never screened', tone: 'neutral', why: 'It has not been screened yet.' }
}

/** The scores the posting has, each against today's threshold for its question. */
function LatestScores({
  posting,
  scores,
}: {
  posting: JobPostingDetailRead
  scores: ScreeningScores
}) {
  const today = posting.screening_today
  // A threshold means nothing for the scores of another model
  const sameModel = areComparable(posting)
  return (
    <>
      <TargetTitle title={posting.matched_target_title} />
      {today.outdated && (
        <p className="hint">
          {sameModel
            ? 'The posting or your Screening Rules changed since: these scores are of what they were.'
            : `These scores are from ${today.scores_model ?? 'another model'}. You screen with ` +
              `${today.model} now, whose thresholds do not apply to them.`}
        </p>
      )}
      <Scores
        scores={scores}
        thresholds={sameModel ? today.thresholds : null}
        caption={sameModel ? "Scores against today's thresholds" : 'Scores'}
      />
    </>
  )
}

function TargetTitle({ title }: { title: string | null }) {
  return (
    <p>
      Target Title: {title === null ? <em>no match</em> : <strong>{title}</strong>}
    </p>
  )
}

/** Every score there is, with whether it passes when there are thresholds to say so. */
function Scores({
  scores,
  thresholds,
  caption,
}: {
  scores: ScreeningScores
  thresholds: PostingThresholdsBody | null
  caption: string
}) {
  const row = (question: ScreeningQuestion, score: number, focus?: Focus, key?: number) => (
    <ScoreRow
      key={key ?? question}
      question={question}
      focus={focus}
      score={score}
      threshold={thresholds?.[question]}
    />
  )
  return (
    <>
      <table className="screening-scores">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Question</th>
            <th scope="col">Score</th>
            {thresholds && (
              <>
                <th scope="col">Needs</th>
                <th scope="col">Result</th>
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {row('title', scores.title)}
          {row('location', scores.location)}
          {scores.focuses === null ? (
            <tr>
              <th scope="row">Focus</th>
              <td colSpan={thresholds ? 3 : 1}>Not asked</td>
            </tr>
          ) : (
            scores.focuses.map((focus, index) => row('focus', focus.score, focus, index))
          )}
        </tbody>
      </table>
      {scores.focuses !== null && scores.focuses.length > 1 && (
        <p className="hint">One passing Focus is enough.</p>
      )}
    </>
  )
}

type Focus = NonNullable<ScreeningScores['focuses']>[number]

function ScoreRow({
  question,
  focus,
  score,
  threshold,
}: {
  question: ScreeningQuestion
  focus?: Focus
  score: number
  threshold: number | undefined
}) {
  const passed = threshold !== undefined && passes(score, threshold)
  return (
    <tr>
      <th scope="row">
        {QUESTIONS[question]}
        {focus && (
          <span className="hint">
            {focus.centres_on}
            {focus.is_not && `, rather than ${focus.is_not}`}
          </span>
        )}
      </th>
      <td>{scoreText(score, threshold)}</td>
      {threshold !== undefined && (
        <>
          <td>{needsText(threshold)}</td>
          <td className={passed ? 'pass' : 'fail'}>{passed ? 'Pass' : 'Fail'}</td>
        </>
      )}
    </tr>
  )
}

function History({ runs }: { runs: ScreeningRunRead[] }) {
  return (
    <details>
      <summary>Screening history ({runs.length})</summary>
      <p className="hint">
        Each run says what it came to at the time. The thresholds it was judged by were not
        recorded.
      </p>
      <ol className="runs">
        {runs.map((run) => (
          <li key={run.id}>
            <div className="badges">
              <When at={run.started_at ?? run.queued_at} />
              <RunBadge run={run} />
              {run.focus_only && <Badge>Focus only</Badge>}
            </div>
            <p className="hint">{run.model ?? 'No model'}</p>
            {run.failure && <p>{run.failure.reason}</p>}
            {run.status === 'done' && run.screened_in === null && (
              <p>Not used: the posting, the Screening Rules or the model changed while it ran.</p>
            )}
            {run.scores && (
              <>
                <TargetTitle title={run.matched_target_title} />
                <Scores scores={run.scores} thresholds={null} caption="Its scores" />
              </>
            )}
            {run.focus_only && run.scores && (
              <p className="hint">
                Only the Focuses were asked: the title and location scores are carried over from
                an earlier run.
              </p>
            )}
          </li>
        ))}
      </ol>
    </details>
  )
}

const STATUSES: Record<ScreeningRunRead['status'], [string, Tone]> = {
  queued: ['Queued', 'accent'],
  running: ['Screening…', 'accent'],
  waiting: ['Waiting', 'accent'],
  done: ['Done', 'neutral'],
  failed: ['Failed', 'bad'],
  skipped: ['Skipped', 'neutral'],
}

function RunBadge({ run }: { run: ScreeningRunRead }) {
  if (run.screened_in !== null) {
    return (
      <Badge tone={run.screened_in ? 'good' : 'warn'}>
        {run.screened_in ? 'Screened in' : 'Screened out'}
      </Badge>
    )
  }
  const [label, tone] = STATUSES[run.status]
  return <Badge tone={tone}>{label}</Badge>
}
