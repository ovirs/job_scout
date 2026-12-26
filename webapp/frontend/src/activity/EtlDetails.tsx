import type { ActivityRead, BoardPullsRead } from '../api/types.gen'
import { Ago } from './Ago'
import { n, plural } from './words'

/** Under the stages, with one of the ETL's picked: what its last run came to. */
export function EtlDetails({
  activity,
  stage,
}: {
  activity: ActivityRead
  stage: 'discovery' | 'pulls'
}) {
  const { as_of: asOf, etl } = activity
  const { discovery, pulls } = etl
  return (
    <>
      <div className="activity-head">
        <h3>{stage === 'discovery' ? 'Discovery' : 'Board pulls'}</h3>
        {stage === 'discovery' ? (
          <a href="#/searches">Open Searches</a>
        ) : (
          <a href="#/watchlist">Open Watchlist</a>
        )}
      </div>
      <p className={etl.overdue ? 'is-bad' : 'hint'}>
        Runs in Airflow every day at 00:00 UTC. It last checked in{' '}
        {etl.checked_in_at ? <Ago asOf={asOf} time={etl.checked_in_at} /> : 'never'}.
      </p>
      {stage === 'discovery' && discovery && (
        <p>
          {plural(discovery.search_runs, 'Search Run')} added{' '}
          {plural(discovery.companies_added, 'company', 'companies')}.{' '}
          {discovery.failed > 0 && (
            <span className="is-bad">
              {n(discovery.failed)} failed
              {discovery.error ? `, the last with: ${discovery.error}` : '.'}
            </span>
          )}
        </p>
      )}
      {stage === 'pulls' && pulls && <Pulls pulls={pulls} />}
    </>
  )
}

function Pulls({ pulls }: { pulls: BoardPullsRead }) {
  const counts = [
    `${n(pulls.ok)} pulled`,
    pulls.rate_limited > 0 && `${n(pulls.rate_limited)} put off by a rate limit`,
    pulls.unchecked > 0 && `${n(pulls.unchecked)} not checked yet`,
    pulls.not_pulled > 0 && `${n(pulls.not_pulled)} not reached`,
    `${n(pulls.failed)} failed`,
    pulls.broken > 0 && `${n(pulls.broken)} given up on as broken`,
  ]
  return (
    <>
      <p>{counts.filter(Boolean).join(', ')}.</p>
      {pulls.failing.length > 0 && (
        <ul className="rows">
          {pulls.failing.map((each, index) => (
            // Two boards may share a company's name
            <li key={`${index} ${each.company}`}>
              <strong>{each.company}</strong>{' '}
              <span className="hint">
                failed {plural(each.consecutive_failures, 'time')} in a row
              </span>
              <div className="is-bad">{each.error}</div>
            </li>
          ))}
        </ul>
      )}
      {pulls.failed > pulls.failing.length && (
        <p className="hint">and {n(pulls.failed - pulls.failing.length)} more on the Watchlist</p>
      )}
    </>
  )
}
