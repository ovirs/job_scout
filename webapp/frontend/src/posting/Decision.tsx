import { useMutation, useQueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { age } from '../age'
import {
  evaluateAnywayMutation,
  evaluateNowMutation,
  getJobPostingQueryKey,
  listEvaluationsQueryKey,
  listJobPostingsQueryKey,
  listWaitsQueryKey,
  rerunEvaluationMutation,
} from '../api/@tanstack/react-query.gen'
import type { EvaluationRead, JobPostingDetailRead } from '../api/types.gen'
import { Badge } from '../Badge'
import { RECOMMENDATIONS, RecommendationBadge, ScoreBadge } from '../EvaluationBadges'
import { modelLabel } from '../ModelChoiceFields'
import { ModelFields, ModelPicker, ReplacedChoice, useRunChoice } from '../ModelPicker'
import { refusal } from '../refusal'
import { Loading, Working } from '../Waiting'
import { latestOf, textOf, verdictKey } from './evaluations'
import { type Evidence, Quotes } from './Evidence'
import { Stale } from './Stale'

/**
 * What the Evaluation says to do about the posting: the state of its latest run with what the
 * user can start, and the current (latest done) one's recommendation, summary and violated Deal
 * Breakers.
 */
export function Decision({
  posting,
  runs,
  isStale,
  current,
  evidence,
}: {
  posting: JobPostingDetailRead
  // The latest first; undefined while they load, null when they could not be loaded
  runs: EvaluationRead[] | null | undefined
  isStale: boolean // whether they could not be refreshed since
  current: EvaluationRead | undefined
  evidence: Evidence
}) {
  return (
    <section className="decision" aria-label="Evaluation">
      <div className="badges">
        <h3>Evaluation</h3>
        {current && (
          <>
            <RecommendationBadge recommendation={current.recommendation!} />
            <ScoreBadge score={current.score!} />
          </>
        )}
      </div>
      {isStale && <Stale what="the Evaluations" />}
      {runs === undefined && <Loading label="Loading the Evaluations…" />}
      {runs === null && <p role="alert">Could not load the posting's Evaluations.</p>}
      {runs && (
        <LatestRun posting={posting} latest={latestOf(runs)} current={current}>
          {current && <Result posting={posting} evaluation={current} evidence={evidence} />}
        </LatestRun>
      )}
    </section>
  )
}

/** How the latest run went and what can be started now, around the current Evaluation, if any
 * (`children`). What the posting needs is a button; running it again, and choosing the model,
 * are folded. */
function LatestRun({
  posting,
  latest,
  current,
  children,
}: {
  posting: JobPostingDetailRead
  latest: EvaluationRead | undefined
  current: EvaluationRead | undefined
  children: ReactNode
}) {
  const queryClient = useQueryClient()
  const path = { job_posting_id: posting.id }
  const onSuccess = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listEvaluationsQueryKey({ path }) }),
      queryClient.invalidateQueries({ queryKey: getJobPostingQueryKey({ path }) }),
      queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() }),
      // A waiting posting's automatic run is replaced, and no longer waits
      queryClient.invalidateQueries({ queryKey: listWaitsQueryKey() }),
    ])
  const rerun = useMutation({ ...rerunEvaluationMutation(), onSuccess })
  const evaluateNow = useMutation({ ...evaluateNowMutation(), onSuccess })
  const waitsFor = posting.waits_for
  const start = waitsFor ? evaluateNow : rerun
  const underWay = (latest?.status === 'queued' || latest?.status === 'running') && !latest.stuck
  // A run held that is no longer due, once the user acted on the posting say, waits for nothing
  const waiting = !underWay && waitsFor !== null
  const failed = !waiting && latest?.status === 'failed'
  const retrying = !waiting && latest !== undefined && (failed || latest.stuck)
  // A retry repeats the run that failed, unless another model is picked
  const run = useRunChoice('evaluation', retrying ? latest.model_choice : null)
  const screenedOut = isScreenedOut(posting)
  // Screened out, it is due nothing: evaluating it once is the lesser of the two ways on
  const once = screenedOut && !waiting && !retrying && !current
  const folded = once || (current !== undefined && !waiting && !retrying)
  const label = waiting
    ? 'Evaluate now'
    : retrying
      ? 'Try again'
      : current
        ? 'Run the Evaluation again'
        : 'Evaluate'
  const button = (
    <button
      type="button"
      className={folded ? undefined : 'primary'}
      disabled={start.isPending}
      aria-busy={start.isPending}
      onClick={() => start.mutate({ path, body: { model_choice: run.choice } })}
    >
      {start.isPending ? 'Queuing…' : label}
    </button>
  )

  return (
    <>
      {underWay && (
        <Working>
          {latest.status === 'queued' ? 'Evaluation queued…' : 'Evaluating the posting…'}
        </Working>
      )}
      {waiting && (
        <p>
          <strong>Waiting.</strong> Automatic work on this posting waits
          {(waitsFor === 'screening' || waitsFor === 'extraction') && ` for its ${waitsFor}`}; the
          notice at the top of the page says why, and what resumes it. Evaluate it now to try it
          yourself.
        </p>
      )}
      {!waiting && latest?.stuck && (
        <p role="alert">The Evaluation got stuck and never finished. Try again to replace it.</p>
      )}
      {failed && (
        <>
          <p>
            <strong>{current ? 'The latest run failed.' : 'Not evaluated.'}</strong>
          </p>
          <p role="alert">{latest.failure?.reason}</p>
        </>
      )}
      {!current && !underWay && !waiting && !retrying && (
        <p>This posting has not been evaluated yet.</p>
      )}
      {!underWay && !folded && (
        <>
          <ReplacedChoice run={run} />
          <div className="actions">{button}</div>
          {run.choice && (
            <details className="run-options">
              <summary>
                Model:{' '}
                {modelLabel(run.choice.provider, run.choice.model, run.choice.effort ?? null)}
              </summary>
              <ModelFields run={run} />
            </details>
          )}
        </>
      )}
      {screenedOut && <EvaluateAnyway posting={posting} onSuccess={onSuccess} />}
      {posting.evaluate_anyway && posting.screened_in === false && (
        <p className="hint">Screened out, and sent on with Evaluate anyway.</p>
      )}
      {current && latest !== current && (
        <p className="hint">Below is the last completed Evaluation, from {age(current.created_at)}.</p>
      )}
      {children}
      {!underWay && folded && (
        <details className="run-options">
          <summary>
            {once ? 'Evaluate it once, leaving it screened out' : 'Run it again, or on another model'}
          </summary>
          <ModelPicker run={run} />
          <div className="actions">{button}</div>
        </details>
      )}
      {start.isError && (
        <p role="alert">{refusal(start.error) ?? 'Could not start the Evaluation. Try again.'}</p>
      )}
    </>
  )
}

/** A Pipeline posting that screened out, which the user has not asked to evaluate anyway. */
function isScreenedOut(posting: JobPostingDetailRead): boolean {
  return posting.screened_in === false && !posting.evaluate_anyway
}

/** Overrules the posting's Screening for good, unlike the other ways to evaluate it. It may
 * start nothing: what was done on the current text is kept. */
function EvaluateAnyway({
  posting,
  onSuccess,
}: {
  posting: JobPostingDetailRead
  onSuccess: () => Promise<unknown>
}) {
  const evaluate = useMutation({ ...evaluateAnywayMutation(), onSuccess })
  return (
    <div className="evaluate-anyway">
      <p>
        <strong>Screened out.</strong> Evaluate anyway overrules that for good: the posting goes
        on as if it had screened in. Whatever was not done yet on its current text starts now, on
        your default models. If its text changes, it is read and evaluated again, while it is
        open and you have neither triaged it nor applied.
      </p>
      <button
        type="button"
        disabled={evaluate.isPending}
        aria-busy={evaluate.isPending}
        onClick={() => evaluate.mutate({ path: { job_posting_id: posting.id } })}
      >
        {evaluate.isPending ? 'Queuing…' : 'Evaluate anyway'}
      </button>
      {evaluate.isError && (
        <p role="alert">
          {refusal(evaluate.error) ?? 'Could not queue the Evaluation. Try again.'}
        </p>
      )}
    </div>
  )
}

/** What the current Evaluation came to, but for its flags and other Deal Breakers. */
function Result({
  posting,
  evaluation,
  evidence,
}: {
  posting: JobPostingDetailRead
  evaluation: EvaluationRead
  evidence: Evidence
}) {
  const violated = evaluation.deal_breaker_verdicts.filter((v) => v.verdict === 'violated')
  return (
    <>
      {textOf(posting, evaluation) === 'changed' && (
        // A triaged posting keeps its Evaluation when its text changes
        <p>
          <Badge tone="warn">Outdated</Badge>{' '}
          {posting.triage !== null
            ? 'Edited since you triaged it: this Evaluation is of the earlier text.'
            : 'The posting changed since it was evaluated.'}
        </p>
      )}
      {violated.length > 0 && (
        <div className="disqualified" role="note">
          <p>
            {evaluation.disqualified_but_recommended ? (
              <>
                <strong>Disqualified but recommended.</strong> The LLM recommended{' '}
                {RECOMMENDATIONS[evaluation.llm_recommendation!].toLowerCase()}, but{' '}
                {violated.length === 1 ? 'a Deal Breaker is' : 'Deal Breakers are'} violated, so it
                is stored as skip.
              </>
            ) : (
              <strong>
                {violated.length === 1 ? 'A Deal Breaker is violated.' : 'Deal Breakers are violated.'}
              </strong>
            )}
          </p>
          <ul>
            {violated.map((verdict) => (
              <li key={verdict.deal_breaker_id}>
                {verdict.deal_breaker_text}
                <div className="hint">{verdict.explanation}</div>
                <Quotes
                  passages={verdict.evidence}
                  quoteOf={verdictKey(verdict)}
                  evidence={evidence}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      <p>{evaluation.summary}</p>
    </>
  )
}
