import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { listWaitsOptions, tryWaitAgainMutation } from './api/@tanstack/react-query.gen'
import type { WaitRead } from './api/types.gen'
import { day } from './CapNotices'
import { PROVIDER_NAMES } from './ModelChoiceFields'
import { refusal } from './refusal'
import { sectionHref } from './settings/sections'

// How often a view of waiting work looks again: a wait's call may go through at any time,
// tried by the worker or made by the user, and work then resumes
export const WAITING_REFRESH_MS = 10_000

// How often the banner looks for a wait while none is in place
const REFRESH_MS = 30_000

/** Above every page while automatic work waits: why, how many postings wait, and what
 * resumes it. Nothing while nothing waits. */
export function WaitBanner() {
  const waits = useQuery({
    ...listWaitsOptions(),
    refetchInterval: (query) => (query.state.data?.length ? WAITING_REFRESH_MS : REFRESH_MS),
  })
  if (!waits.data?.length) return null
  return (
    <div className="wait-banners">
      {waits.data.map((wait) => (
        <WaitNotice key={wait.id} wait={wait} />
      ))}
    </div>
  )
}

function WaitNotice({ wait }: { wait: WaitRead }) {
  const queryClient = useQueryClient()
  const tryAgain = useMutation({
    ...tryWaitAgainMutation(),
    // Whatever waited may be under way again, on any page
    onSettled: () => queryClient.invalidateQueries(),
  })
  // The First Run Budget's covers every Provider, for First Runs alone
  const name = wait.model ?? (wait.provider ? PROVIDER_NAMES[wait.provider] : 'First Runs')
  return (
    <section className="wait-banner" role="status" aria-label={`Automatic work on ${name} waits`}>
      <p>
        <strong>{headline(wait, name)}</strong> {postingsWaiting(wait.waiting_postings)} Work you
        start yourself still runs.
      </p>
      {wait.detail && <p className="wait-detail">{wait.detail}</p>}
      <div className="actions">
        <span>{resumes(wait, name)}</span>
        {wait.reason === 'account' && (
          <button
            type="button"
            disabled={tryAgain.isPending}
            aria-busy={tryAgain.isPending}
            onClick={() => tryAgain.mutate({ path: { wait_id: wait.id } })}
          >
            {tryAgain.isPending ? 'Trying…' : 'Try again'}
          </button>
        )}
      </div>
      {tryAgain.isError && (
        <p role="alert">{refusal(tryAgain.error) ?? 'Could not try again. Try once more.'}</p>
      )}
    </section>
  )
}

function headline(wait: WaitRead, name: string): string {
  switch (wait.reason) {
    case 'account':
      return `${name} refuses calls because of your account.`
    case 'monthly_cap':
      return `${name} reached its Monthly Cap.`
    case 'first_run_budget':
      return 'First Runs used up the First Run Budget.'
    case 'no_price':
      return `${name} has no price, so what its calls cost would be unknown.`
  }
}

function postingsWaiting(count: number): string {
  if (count === 0) return 'No posting waits yet.'
  return count === 1 ? '1 posting waits.' : `${count} postings wait.`
}

/** What resumes the work, with a link to the section of Settings where the user can. */
function resumes(wait: WaitRead, name: string): ReactNode {
  switch (wait.reason) {
    case 'account': {
      const at = wait.next_try_at
        ? new Date(wait.next_try_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
        : null
      return (
        <>
          Work resumes once a call goes through: add credit with {name}, or{' '}
          <a href={sectionHref('accounts')}>save a new key in Settings</a>.
          {at && ` One call is tried again at ${at}.`}
        </>
      )
    }
    case 'monthly_cap':
      return (
        <>
          Work resumes on {wait.resumes_on ? day(wait.resumes_on) : 'the first of next month'}{' '}
          (UTC), or once you{' '}
          <a href={sectionHref('accounts')}>raise or turn off the cap in Settings</a>. First Runs
          do not count toward it, so it holds none of their work.
        </>
      )
    case 'first_run_budget':
      return (
        <>
          Their work resumes once you{' '}
          <a href={sectionHref('discover')}>
            raise or turn off the First Run Budget in Settings
          </a>
          : no new month renews it. Other work goes on.
        </>
      )
    case 'no_price':
      return (
        <>
          Work resumes once you{' '}
          <a href={sectionHref('models')}>add its price under Models and prices in Settings</a>.
        </>
      )
  }
}
