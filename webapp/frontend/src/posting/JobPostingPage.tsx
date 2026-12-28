import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { age } from '../age'
import { ApplicationAction } from '../ApplicationPage'
import {
  closeJobPostingMutation,
  getJobPostingOptions,
  getPostingCostsOptions,
  listEvaluationsOptions,
  listEvaluationsQueryKey,
  listPostingScreeningsOptions,
  reopenJobPostingMutation,
} from '../api/@tanstack/react-query.gen'
import type {
  EvaluationRead,
  ExtractedFields,
  JobPostingDetailRead,
  PostingCostsRead,
  ScreeningRunRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { ExtractedFacts, salaryText, WORKPLACE_TYPES } from '../ExtractedFacts'
import { PostingNotes } from '../Notes'
import { showChanged } from '../postingCache'
import { TriageButtons } from '../TriageButtons'
import { Loading } from '../Waiting'
import { WAITING_REFRESH_MS } from '../WaitBanner'
import { CompanyLogo } from '../watchlist/CompanyLogo'
import { Costs } from './Costs'
import { Decision } from './Decision'
import { EvaluationHistory } from './EvaluationHistory'
import { currentOf, latestOf } from './evaluations'
import { type Evidence, Reader, useEvidence } from './Evidence'
import { Findings } from './Findings'
import { Fold } from './Fold'
import { Screening } from './Screening'
import { Stale } from './Stale'

/**
 * What the page shows changes by itself: the posting is screened, read, evaluated, edited by its
 * company or closed. Whether more is to come takes the whole of its automatic work to tell, so
 * the page does not try to: while it is open it looks again every `WAITING_REFRESH_MS`, and
 * every second during an Evaluation. So its reads, made apart, never differ for long.
 */
export function JobPostingPage({ id }: { id: number }) {
  const queryClient = useQueryClient()
  const path = { job_posting_id: id }
  const posting = useQuery({
    ...getJobPostingOptions({ path }),
    refetchInterval: (query) => {
      const found = query.state.data
      if (!found) return false
      const status = found.evaluation_status
      if (status === 'queued' || status === 'running') return 1000
      const evaluations = queryClient.getQueryData<EvaluationRead[]>(
        listEvaluationsQueryKey({ path }),
      )
      return evaluations && isApart(found, evaluations) ? 1000 : WAITING_REFRESH_MS
    },
  })
  const status = posting.data?.evaluation_status
  const runs = useQuery({
    ...listEvaluationsOptions({ path }),
    refetchInterval: (query) => {
      const found = query.state.data ?? []
      const latest = latestOf(found)
      const underWay = latest?.status === 'queued' || latest?.status === 'running'
      if (underWay && !latest.stuck) return 1000
      // Not yet as the posting says
      if (status && status !== 'waiting' && status !== latest?.status) return 1000
      const apart = posting.data && query.state.data && isApart(posting.data, found)
      return apart ? 1000 : WAITING_REFRESH_MS
    },
  })
  const screenings = useQuery({
    ...listPostingScreeningsOptions({ path }),
    refetchInterval: WAITING_REFRESH_MS,
  })
  const costs = useQuery({
    ...getPostingCostsOptions({ path }),
    refetchInterval: WAITING_REFRESH_MS,
  })

  // What was loaded stays when a later look at it fails, and the posting stays readable when
  // only what stands beside it could not be loaded
  if (posting.data) {
    return (
      <JobPostingView
        posting={posting.data}
        runs={loaded(runs)}
        screenings={loaded(screenings)}
        costs={loaded(costs)}
        stale={{
          posting: posting.isRefetchError,
          runs: runs.isRefetchError,
          screenings: screenings.isRefetchError,
          costs: costs.isRefetchError,
        }}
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

function JobPostingView({
  posting,
  runs,
  screenings,
  costs,
  stale,
}: {
  posting: JobPostingDetailRead
  runs: EvaluationRead[] | null | undefined
  screenings: ScreeningRunRead[] | null | undefined
  costs: PostingCostsRead | null | undefined
  // Which of them were loaded, but could not be refreshed since
  stale: { posting: boolean; runs: boolean; screenings: boolean; costs: boolean }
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
      {stale.posting && <Stale what="the posting" />}
      <div className="posting-columns">
        <Identity posting={posting} evidence={evidence} />
        <aside aria-label="Your decision">
          <div className="posting-actions">
            <TriageButtons posting={posting} />
            <ApplicationAction posting={posting} />
          </div>
          <Decision
            posting={posting}
            runs={runs}
            isStale={stale.runs}
            current={current}
            evidence={evidence}
          />
          <PostingNotes
            postingId={posting.id}
            applicationId={posting.application?.id ?? null}
            defaultOpen={posting.triage !== null}
          />
          <Fold title="Facts">
            {posting.extracted_fields ? (
              <ExtractedFacts facts={posting.extracted_fields} withWorkplace />
            ) : (
              <p>Nothing has been read out of the description yet.</p>
            )}
          </Fold>
          {current && (
            <Findings
              posting={posting}
              evaluation={current}
              isStale={stale.runs}
              evidence={evidence}
            />
          )}
          <Costs costs={costs} isStale={stale.costs} />
          <Screening posting={posting} runs={screenings} stale={stale} />
          {runs && runs.length > 0 && <EvaluationHistory runs={runs} isStale={stale.runs} />}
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
  const onSuccess = (changed: JobPostingDetailRead) => showChanged(queryClient, changed)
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
