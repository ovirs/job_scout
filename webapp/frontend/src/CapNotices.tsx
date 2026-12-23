import { useQuery } from '@tanstack/react-query'
import { listSearchRequestsOptions } from './api/@tanstack/react-query.gen'
import type { SearchRequestsRead } from './api/types.gen'

/** A date of the API's (`YYYY-MM-DD`), as the user reads it, such as 1 January 2027. */
export function day(isoDate: string): string {
  return new Date(`${isoDate}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
  })
}

/** Why Discovery on a Search Provider has stopped for the month, and when it resumes: the one
 * wording Settings and the Searches screen share. */
export function capStopped(usage: SearchRequestsRead): string {
  const held = usage.held > 0 ? `, and ${usage.held} are held by runs not reported yet` : ''
  const why =
    `Discovery on ${usage.name} has stopped: its Monthly Cap of ${usage.monthly_cap} requests ` +
    `leaves ${usage.left ?? 0} this month (${usage.requests} are used${held}), fewer than the ` +
    `${usage.run_pages} a run reads.`
  const resumes =
    usage.resumes_on === null
      ? ' A whole month of it is fewer too, so its Search Runs wait until you raise or turn ' +
        'off its cap, or read fewer pages a run, in Settings.'
      : ` Its Search Runs wait, and resume on ${day(usage.resumes_on)}, or sooner if you ` +
        'raise its cap or read fewer pages a run in Settings.'
  return `${why}${resumes} Any other Search Provider goes on.`
}

/** A notice for each Search Provider whose Monthly Cap has stopped Discovery on it. */
export function CapNotices() {
  const usage = useQuery(listSearchRequestsOptions())

  if (usage.isError) return <p role="alert">Could not load this month's search requests.</p>
  return (
    <>
      {usage.data
        ?.filter((each) => each.stopped)
        .map((each) => (
          <p key={each.search_provider} role="alert">
            {capStopped(each)}
          </p>
        ))}
    </>
  )
}
