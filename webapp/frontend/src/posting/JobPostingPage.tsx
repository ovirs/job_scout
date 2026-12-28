import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { useEffect } from 'react'
import { age } from '../age'
import { ApplicationAction } from '../ApplicationPage'
import {
  closeJobPostingMutation,
  getJobPostingOptions,
  getJobPostingQueryKey,
  listEvaluationsOptions,
  listEvaluationsQueryKey,
  listJobPostingsQueryKey,
  listPostingScreeningsOptions,
  listPostingScreeningsQueryKey,
  reopenJobPostingMutation,
} from '../api/@tanstack/react-query.gen'
import type {
  EvaluationRead,
  ExtractedFields,
  JobPostingDetailRead,
  PostingScreeningsRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { ExtractedFacts, salaryText, WORKPLACE_TYPES } from '../ExtractedFacts'
import { PostingNotes } from '../Notes'
import { TriageButtons } from '../TriageButtons'
import { Loading } from '../Waiting'
import { WAITING_REFRESH_MS } from '../WaitBanner'
import { CompanyLogo } from '../watchlist/CompanyLogo'
import { Decision } from './Decision'
import { EvaluationHistory } from './EvaluationHistory'
import { currentOf, latestOf } from './evaluations'
import { type Evidence, Reader, useEvidence } from './Evidence'
import { Findings } from './Findings'
import { Fold } from './Fold'
import { Screening } from './Screening'

export function JobPostingPage({ id }: { id: number }) {
  const queryClient = useQueryClient()
  const path = { job_posting_id: id }
  const posting = useQuery({
    ...getJobPostingOptions({ path }),
    // Poll while its Evaluation is under way, which its extraction may be with, and more slowly
    // while a step of its work waits or is still to come, or it is being screened
    refetchInterval: (query) => {
      const found = query.state.data
      if (!found) return false
      const status = found.evaluation_status
      if (status === 'queued' || status === 'running') return 1000
      const evaluations = queryClient.getQueryData<EvaluationRead[]>(
        listEvaluationsQueryKey({ path }),
      )
      if (evaluations && isApart(found, evaluations)) return 1000
      const screenings = queryClient.getQueryData<PostingScreeningsRead>(
        listPostingScreeningsQueryKey({ path }),
      )
      const more = found.waits_for || found.work_coming || isScreening(screenings)
      return more ? WAITING_REFRESH_MS : false
    },
  })
  const status = posting.data?.evaluation_status
  const waits = Boolean(posting.data?.waits_for)
  const runs = useQuery({
    ...listEvaluationsOptions({ path }),
    // Poll while the latest Evaluation is under way, and not stuck, or is not yet as the posting
    // says; more slowly while the posting's work waits
    refetchInterval: (query) => {
      const found = query.state.data ?? []
      const latest = latestOf(found)
      const underWay = latest?.status === 'queued' || latest?.status === 'running'
      if (underWay && !latest.stuck) return 1000
      if (status && status !== 'waiting' && status !== latest?.status) return 1000
      if (posting.data && query.state.data && isApart(posting.data, found)) return 1000
      return waits ? WAITING_REFRESH_MS : false
    },
  })
  const screenings = useQuery({
    ...listPostingScreeningsOptions({ path }),
    refetchInterval: (query) =>
      posting.data?.waits_for === 'screening' || isScreening(query.state.data)
        ? WAITING_REFRESH_MS
        : false,
  })
  useRefreshOnceScreened(id, posting.data !== undefined, screenings.data)

  // What was loaded stays when a later look at it fails, and the posting stays readable when
  // only what stands beside it could not be loaded
  if (posting.data) {
    return (
      <JobPostingView
        posting={posting.data}
        runs={loaded(runs)}
        screenings={loaded(screenings)}
      />
    )
  }
  if (posting.isPending) return <Loading />
  return <p role="alert">Could not load the job posting.</p>
}

/** A query's data; undefined while it first loads, null once that failed, until a later try
 * gets it. */
function loaded<T>(query: UseQueryResult<T, unknown>): T | null | undefined {
  return query.data ?? (query.errorUpdateCount > 0 ? null : undefined)
}

/** Whether the posting and its Evaluations, which are read apart, are of different moments. */
function isApart(posting: JobPostingDetailRead, runs: EvaluationRead[]): boolean {
  return posting.evaluation?.id !== currentOf(runs)?.id
}

function isScreening(screenings: PostingScreeningsRead | undefined): boolean {
  const status = screenings?.runs[0]?.status
  return status === 'queued' || status === 'running' || status === 'waiting'
}

/** Look at the posting again whenever its latest Screening run has ended. On opening the page
 * too: the run may have ended after the posting was read, whichever arrived first. So not
 * before the posting `isLoaded`: until then the look would only join the one under way. */
function useRefreshOnceScreened(
  id: number,
  isLoaded: boolean,
  screenings: PostingScreeningsRead | undefined,
) {
  const queryClient = useQueryClient()
  const latest = screenings?.runs[0]
  const ended = latest !== undefined && !isScreening(screenings) ? latest.id : null
  useEffect(() => {
    if (ended === null || !isLoaded) return
    const queryKey = getJobPostingQueryKey({ path: { job_posting_id: id } })
    void queryClient.invalidateQueries({ queryKey })
  }, [queryClient, id, isLoaded, ended])
}

function JobPostingView({
  posting,
  runs,
  screenings,
}: {
  posting: JobPostingDetailRead
  runs: EvaluationRead[] | null | undefined
  screenings: PostingScreeningsRead | null | undefined
}) {
  const current = runs ? currentOf(runs) : undefined
  const evidence = useEvidence(posting, current)

  return (
    <article className="posting">
      <div className="posting-top">
        <a href="#/">‹ Job Postings</a>
        <span className="hint">
          Added {age(posting.created_at)}
          {posting.ats_published_at && ` · published ${age(posting.ats_published_at)}`}
        </span>
        {posting.url && (
          <a href={posting.url} target="_blank" rel="noreferrer">
            Original posting
          </a>
        )}
        <CloseOrReopen posting={posting} />
      </div>
      <div className="posting-columns">
        <Identity posting={posting} evidence={evidence} />
        <aside aria-label="Your decision">
          <div className="posting-actions">
            <TriageButtons posting={posting} />
            <ApplicationAction posting={posting} />
          </div>
          <Decision posting={posting} runs={runs} current={current} evidence={evidence} />
          <PostingNotes
            postingId={posting.id}
            applicationId={posting.application?.id ?? null}
            defaultOpen={posting.triage !== null}
          />
          <Screening posting={posting} screenings={screenings} />
          <Fold title="Facts">
            {posting.extracted_fields ? (
              <ExtractedFacts facts={posting.extracted_fields} withWorkplace />
            ) : (
              <p>Nothing has been read out of the description yet.</p>
            )}
          </Fold>
          {current && <Findings posting={posting} evaluation={current} evidence={evidence} />}
          {runs && runs.length > 0 && <EvaluationHistory runs={runs} />}
        </aside>
        <Reader evidence={evidence}>
          {posting.description.trim() === '' ? (
            <p className="hint">This posting has no description yet.</p>
          ) : (
            <div className="description">{evidence.field('description')}</div>
          )}
          {posting.pasted_text !== null && (
            <details>
              <summary>Everything you pasted</summary>
              <div className="description">{posting.pasted_text}</div>
            </details>
          )}
        </Reader>
      </div>
      {evidence.passage}
    </article>
  )
}

/** What the job is, over its description. */
function Identity({ posting, evidence }: { posting: JobPostingDetailRead; evidence: Evidence }) {
  return (
    <header className="posting-identity">
      <p className="posting-company">
        <CompanyLogo url={posting.company_logo_url} name={posting.company} />
        <span>{evidence.field('company')}</span>
      </p>
      <h2>{evidence.field('title')}</h2>
      <ul className="posting-envelope">
        {posting.location_text && <li>{evidence.field('location_text')}</li>}
        {posting.workplace_type && <li>{WORKPLACE_TYPES[posting.workplace_type]}</li>}
        <li>
          <Salary facts={posting.extracted_fields} />
        </li>
      </ul>
    </header>
  )
}

/** The first salary the posting states: the others are among the Facts. */
function Salary({ facts }: { facts: ExtractedFields | null }) {
  if (facts === null) return <span className="missing">Salary not read yet</span>
  const [first, ...others] = facts.salary_ranges
  if (!first) return <span className="missing">No salary stated</span>
  return (
    <>
      <strong>{salaryText(first)}</strong>
      {others.length > 0 && <span className="hint"> + {others.length} more under Facts</span>}
    </>
  )
}

/** A Manual Entry is closed only by the user, and closing never deletes it. */
function CloseOrReopen({ posting }: { posting: JobPostingDetailRead }) {
  const queryClient = useQueryClient()
  const onSuccess = async (changed: JobPostingDetailRead) => {
    queryClient.setQueryData(getJobPostingQueryKey({ path: { job_posting_id: changed.id } }), changed)
    await queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() })
  }
  const close = useMutation({ ...closeJobPostingMutation(), onSuccess })
  const reopen = useMutation({ ...reopenJobPostingMutation(), onSuccess })
  const path = { job_posting_id: posting.id }

  return (
    <div className="actions">
      {posting.closed_at ? (
        <>
          <Badge tone="warn">Closed {age(posting.closed_at)}</Badge>
          <button
            type="button"
            disabled={reopen.isPending}
            aria-busy={reopen.isPending}
            onClick={() => reopen.mutate({ path })}
          >
            Reopen
          </button>
        </>
      ) : (
        <button
          type="button"
          title="The role is filled or the posting is gone"
          disabled={close.isPending}
          aria-busy={close.isPending}
          onClick={() => close.mutate({ path })}
        >
          Close posting
        </button>
      )}
      {(close.isError || reopen.isError) && <p role="alert">Could not save. Try again.</p>}
    </div>
  )
}
