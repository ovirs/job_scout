import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { age } from './age'
import { ApplicationStateBadge } from './ApplicationPage'
import {
  evaluateAnywayMutation,
  evaluateNowMutation,
  listJobPostingsOptions,
  listJobPostingsQueryKey,
  listWaitsQueryKey,
  rerunEvaluationMutation,
  rerunUnactedEvaluationsMutation,
} from './api/@tanstack/react-query.gen'
import type { JobPostingRead, ListJobPostingsData, ScreeningQuestion } from './api/types.gen'
import { Badge } from './Badge'
import { RecommendationBadge, ScoreBadge } from './EvaluationPanel'
import { refusal } from './refusal'
import { TriageButtons } from './TriageButtons'
import { Loading } from './Waiting'
import { WAITING_REFRESH_MS } from './WaitBanner'

type ListName = NonNullable<NonNullable<ListJobPostingsData['query']>['list']>
type Sort = NonNullable<NonNullable<ListJobPostingsData['query']>['sort']>

/** `sort` is how the list is ordered until the user picks otherwise. */
const LISTS: { name: ListName; label: string; sort: Sort; empty: string }[] = [
  { name: 'inbox', sort: 'score', label: 'Inbox', empty: 'Nothing waiting for your call.' },
  {
    name: 'screened-out',
    sort: 'near-miss',
    label: 'Screened out',
    empty: 'No open posting screened out.',
  },
  { name: 'skip', sort: 'score', label: 'Skip list', empty: 'Nothing recommended to skip.' },
  { name: 'not-evaluated', sort: 'age', label: 'Not evaluated', empty: 'Every untriaged posting is evaluated.' },
  { name: 'shortlist', sort: 'age', label: 'Shortlist', empty: 'No postings you are interested in.' },
  { name: 'later', sort: 'age', label: 'Later', empty: 'No postings set aside for later.' },
  { name: 'ignored', sort: 'age', label: 'Ignored', empty: 'No ignored postings.' },
]

const SORTS: { sort: Sort; label: string }[] = [
  { sort: 'score', label: 'Score, highest first' },
  { sort: 'near-miss', label: 'Near misses first' },
  { sort: 'age', label: 'Age, newest first' },
]

/** The Screening questions, as the Screened out list names them. */
const QUESTIONS: { question: ScreeningQuestion; label: string }[] = [
  { question: 'title', label: 'Title' },
  { question: 'location', label: 'Location' },
  { question: 'focus', label: 'Focus' },
]

export function PostingLists() {
  const [list, setList] = useState(LISTS[0])
  const [sort, setSort] = useState<Sort>(LISTS[0].sort)
  const [failing, setFailing] = useState<ScreeningQuestion | ''>('')
  const name = list.name
  const screenedOut = name === 'screened-out'
  // Near misses only mean something on the Screened out list, and the score elsewhere
  const sorts = SORTS.filter((s) => s.sort !== (screenedOut ? 'score' : 'near-miss'))
  const postings = useQuery({
    ...listJobPostingsOptions({
      query: { list: name, sort, failing: screenedOut && failing ? failing : undefined },
    }),
    // Poll while the worker has Evaluations still to run, and more slowly while some wait
    refetchInterval: (query) => {
      const statuses = query.state.data?.map((p) => p.evaluation_status) ?? []
      if (statuses.some((status) => status === 'queued' || status === 'running')) return 1000
      return query.state.data?.some((p) => p.waits_for) ? WAITING_REFRESH_MS : false
    },
  })

  return (
    <section>
      <h2>Job postings</h2>
      <div className="segmented" role="tablist" aria-label="Lists">
        {LISTS.map((l) => (
          <button
            key={l.name}
            type="button"
            role="tab"
            aria-selected={l.name === name}
            onClick={() => {
              setList(l)
              setSort(l.sort)
            }}
          >
            {l.label}
          </button>
        ))}
      </div>
      <label className="inline">
        Sort by{' '}
        <select value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
          {sorts.map((s) => (
            <option key={s.sort} value={s.sort}>
              {s.label}
            </option>
          ))}
        </select>
      </label>
      {screenedOut && (
        <label className="inline">
          {' '}Failing{' '}
          <select
            value={failing}
            onChange={(e) => setFailing(e.target.value as ScreeningQuestion | '')}
          >
            <option value="">Any question</option>
            {QUESTIONS.map((q) => (
              <option key={q.question} value={q.question}>
                {q.label}
              </option>
            ))}
          </select>
        </label>
      )}
      <RerunUnacted />
      {postings.isPending && <Loading />}
      {postings.isError && <p role="alert">Could not load the job postings.</p>}
      {postings.data?.length === 0 && <p>{list.empty}</p>}
      {postings.data && postings.data.length > 0 && (
        <ul className="rows">
          {postings.data.map((posting) => (
            <PostingRow key={posting.id} posting={posting} />
          ))}
        </ul>
      )}
    </section>
  )
}

function PostingRow({ posting }: { posting: JobPostingRead }) {
  const evaluation = posting.evaluation
  return (
    <li>
      <a href={`#/job-postings/${posting.id}`}>{posting.title}</a> · {posting.company} ·{' '}
      {age(posting.created_at)}
      {evaluation && (
        <>
          <ScoreBadge score={evaluation.score} />
          <RecommendationBadge recommendation={evaluation.recommendation} />
        </>
      )}
      {posting.application && (
        <ApplicationStateBadge
          state={posting.application.state}
          href={`#/applications/${posting.application.id}`}
          prefix="Application: "
        />
      )}
      {posting.closed_at && <Badge>Closed on {posting.closed_at.slice(0, 10)}</Badge>}
      {evaluation && (
        <>
          {evaluation.outdated && (
            // An acted-on posting keeps its Evaluation when its text changes; an untriaged
            // one is evaluated again
            <Badge tone="warn">
              {posting.triage ? 'Edited since you triaged it' : 'Edited since evaluated'}
            </Badge>
          )}
          {evaluation.disqualified_but_recommended && (
            <Badge tone="bad" dot>
              Disqualified but recommended:{' '}
              {evaluation.violated_deal_breakers.map((d) => d.deal_breaker_text).join('; ')}
            </Badge>
          )}
          <p className="summary" title={evaluation.summary}>
            {evaluation.summary}
          </p>
        </>
      )}
      {screenedOutOf(posting) ? (
        <ScreenedOut posting={posting} />
      ) : (
        (!evaluation || posting.waits_for) && <NotEvaluated posting={posting} />
      )}
      <TriageButtons posting={posting} />
    </li>
  )
}

/** Re-run the Evaluation of every open posting not acted on, after the user inputs change. */
function RerunUnacted() {
  const queryClient = useQueryClient()
  const rerun = useMutation({
    ...rerunUnactedEvaluationsMutation(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() }),
  })
  const queued = rerun.data?.length
  return (
    <p className="actions">
      <button
        type="button"
        disabled={rerun.isPending}
        aria-busy={rerun.isPending}
        onClick={() => rerun.mutate({})}
      >
        {rerun.isPending ? 'Queuing…' : 'Re-run all I have not acted on'}
      </button>
      <span className="hint">
        {queued === undefined
          ? 'Evaluates every open, untriaged posting again with your current inputs.'
          : queued === 1
            ? 'Queued 1 Evaluation.'
            : `Queued ${queued} Evaluations.`}
      </span>
      {rerun.isError && <span role="alert">Could not queue the Evaluations. Try again.</span>}
    </p>
  )
}

/** What a posting whose work waits is waiting for. */
const WAITING_LABELS: Record<NonNullable<JobPostingRead['waits_for']>, string> = {
  screening: 'Screening waiting',
  extraction: 'Extraction waiting',
  evaluation: 'Evaluation waiting',
}

/** Why a posting has no Evaluation of its text yet, with a retry when it failed, and a way past
 * what its work waits for. */
function NotEvaluated({ posting }: { posting: JobPostingRead }) {
  const status = posting.evaluation_status
  const underWay = status === 'queued' || status === 'running'
  const label =
    status === 'queued'
      ? 'Evaluation queued'
      : status === 'running'
        ? 'Evaluating…'
        : posting.waits_for
          ? WAITING_LABELS[posting.waits_for]
          : 'Not evaluated'
  return (
    <p className="hint">
      <Badge tone={underWay ? 'accent' : 'neutral'} busy={underWay}>
        {label}
      </Badge>
      {!posting.waits_for && posting.evaluation_failure && ` ${posting.evaluation_failure.reason}`}
      {(status === 'failed' || posting.waits_for) && (
        <>
          {' '}
          <StartEvaluation posting={posting} />
        </>
      )}
    </p>
  )
}

/** Evaluates a posting whose work waits now, or one whose Evaluation failed again. */
function StartEvaluation({ posting }: { posting: JobPostingRead }) {
  const queryClient = useQueryClient()
  // A waiting posting's automatic run is replaced, and no longer waits
  const onSuccess = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() }),
      queryClient.invalidateQueries({ queryKey: listWaitsQueryKey() }),
    ])
  const rerun = useMutation({ ...rerunEvaluationMutation(), onSuccess })
  const evaluateNow = useMutation({ ...evaluateNowMutation(), onSuccess })
  const start = posting.waits_for ? evaluateNow : rerun
  return (
    <>
      <button
        type="button"
        disabled={start.isPending}
        aria-busy={start.isPending}
        onClick={() => start.mutate({ path: { job_posting_id: posting.id } })}
      >
        {posting.waits_for ? 'Evaluate now' : 'Try again'}
      </button>
      {start.isError && (
        <span role="alert">
          {' '}
          {refusal(start.error) ?? 'Could not queue the Evaluation. Try again.'}
        </span>
      )}
    </>
  )
}

/** A Pipeline posting that screened out, which the user has not asked to evaluate anyway. */
function screenedOutOf(posting: JobPostingRead): boolean {
  return posting.screened_in === false && !posting.evaluate_anyway
}

/** A screened-out posting's Screening Scores, those that failed marked with the threshold
 * they needed, and the user's override. */
function ScreenedOut({ posting }: { posting: JobPostingRead }) {
  const queryClient = useQueryClient()
  const evaluate = useMutation({
    ...evaluateAnywayMutation(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() }),
  })
  const scores = posting.screening_scores
  const needs = (question: ScreeningQuestion) =>
    posting.screening_failed.find((failed) => failed.question === question)?.threshold
  const noFocusToCheck =
    scores !== null &&
    posting.screening_failed.length === 0 &&
    !posting.focus_check_due &&
    posting.description.trim() === ''
  return (
    <div className="hint">
      <Badge>Screened out</Badge>{' '}
      {scores && (
        <ul className="scores" aria-label="Screening Scores">
          <ScoreItem label="Title" score={scores.title} needs={needs('title')} />
          <ScoreItem label="Location" score={scores.location} needs={needs('location')} />
          {scores.focuses?.map((focus, index) => (
            <ScoreItem
              key={index}
              label={`Focus: ${focus.centres_on}`}
              score={focus.score}
              needs={needs('focus')}
            />
          ))}
        </ul>
      )}{' '}
      {posting.focus_check_due && <Badge tone="accent">Waiting for a Focus check</Badge>}
      {noFocusToCheck && 'No description yet to check a Focus against.'}{' '}
      <button
        type="button"
        disabled={evaluate.isPending}
        aria-busy={evaluate.isPending}
        onClick={() => evaluate.mutate({ path: { job_posting_id: posting.id } })}
      >
        {evaluate.isPending ? 'Queuing…' : 'Evaluate anyway'}
      </button>
      {posting.waits_for && (
        <>
          {' '}
          <StartEvaluation posting={posting} />
        </>
      )}
      {evaluate.isError && (
        <span role="alert">
          {' '}
          {refusal(evaluate.error) ?? 'Could not queue the Evaluation. Try again.'}
        </span>
      )}
    </div>
  )
}

/** One Screening Score; one that failed says the threshold it needed. */
function ScoreItem({ label, score, needs }: { label: string; score: number; needs?: number }) {
  return (
    <li>
      <Badge tone={needs === undefined ? 'neutral' : 'warn'}>
        {label} {score.toFixed(2)}
        {needs !== undefined && `, needs ${needs.toFixed(2)}`}
      </Badge>
    </li>
  )
}
