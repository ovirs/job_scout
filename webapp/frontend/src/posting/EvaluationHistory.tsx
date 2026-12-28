import { age } from '../age'
import type { EvaluationRead } from '../api/types.gen'
import { Badge } from '../Badge'
import { RecommendationBadge, ScoreBadge } from '../EvaluationBadges'
import { modelLabel } from '../ModelChoiceFields'
import { Fold } from './Fold'
import { Stale } from './Stale'

const STATUSES: Record<EvaluationRead['status'], string> = {
  queued: 'Queued',
  running: 'Evaluating',
  waiting: 'Waiting',
  done: 'Done',
  failed: 'Not evaluated',
  skipped: 'Skipped',
}

/** Every run, the latest first, with what it was made with, so runs can be compared. */
export function EvaluationHistory({
  runs,
  isStale,
}: {
  runs: EvaluationRead[]
  isStale: boolean // whether they could not be refreshed since
}) {
  return (
    <Fold title="Evaluation history" glance={<span className="hint">{runs.length}</span>}>
      {isStale && <Stale what="the Evaluations" />}
      <ol className="runs">
        {runs.map((run) => (
          <li key={run.id}>
            <div className="badges">
              <When at={run.created_at} />
              {run.status === 'done' ? (
                <>
                  <RecommendationBadge recommendation={run.recommendation!} />
                  <ScoreBadge score={run.score!} />
                </>
              ) : (
                <Badge>{run.stuck ? 'Stuck' : STATUSES[run.status]}</Badge>
              )}
              {run.outdated && <Badge tone="warn">Outdated</Badge>}
            </div>
            {run.failure && <p>{run.failure.reason}</p>}
            <p className="hint">
              {madeWith(run)} · Prompt {run.prompt_version ?? '–'}
            </p>
            <p className="hint">{inputsOf(run)}</p>
          </li>
        ))}
      </ol>
    </Fold>
  )
}

/** When a run was made: how long ago, and the moment. */
export function When({ at }: { at: string }) {
  return (
    <time dateTime={at}>
      <strong>{age(at)}</strong> <span className="hint">{new Date(at).toLocaleString()}</span>
    </time>
  )
}

/** The Provider, model and effort a run was made with: the model the Provider reported once
 * it answered, else the one it was queued with. */
function madeWith(run: EvaluationRead) {
  const choice = run.model_choice
  const provider = run.provider ?? choice?.provider
  const model = run.model ?? choice?.model
  if (!provider || !model) return 'No model'
  return modelLabel(provider, model, choice?.effort ?? null)
}

/** The versions of the User Inputs it was made from. */
function inputsOf(run: EvaluationRead): string {
  // Recorded with the posting's text when it ran, which `outdated` is judged by
  if (run.outdated === null) return 'Input versions not recorded'
  const version = (number: number | null) => (number === null ? 'none' : `v${number}`)
  return [
    `Career Profile ${version(run.career_profile_version_number)}`,
    `Preferences ${version(run.preferences_version_number)}`,
    `Deal Breakers ${version(run.deal_breaker_set_version_number)}`,
  ].join(' · ')
}
