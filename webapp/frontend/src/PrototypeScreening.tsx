import type { JobPostingRead, ScreeningScores, ScreeningQuestion } from './api/types.gen'
import { Badge } from './Badge'

type Thresholds = Record<ScreeningQuestion, number>
type Run = {
  at: string
  status: string
  outcome: boolean | null
  target: string | null
  scores: ScreeningScores | null
  model: string | null
  reason: string | null
  focus_only: boolean
}
export type Screening = { today: Thresholds; runs: Run[] }

export function Outcome({ p }: { p: JobPostingRead }) {
  if (p.source === 'manual') return <Badge>Manual · never screened</Badge>
  if (p.screened_in === null)
    return <Badge>{p.waits_for === 'screening' ? 'Screening waiting' : 'Not screened yet'}</Badge>
  return (
    <Badge tone={p.screened_in ? 'good' : 'warn'} dot>
      {p.screened_in ? 'Screened in' : 'Screened out'}
    </Badge>
  )
}

function Scores({ scores, today }: { scores: ScreeningScores; today?: Thresholds }) {
  function score(question: ScreeningQuestion, name: string, value: number) {
    const limit = today?.[question]
    const pass = limit !== undefined && value >= limit
    const rounded = value.toFixed(2)
    const display =
      limit !== undefined && Number(rounded) === limit && !pass ? '< ' + rounded : rounded
    return (
      <div className="pr-score" title={String(value)}>
        <span>{name}</span>
        {limit !== undefined && (
          <span className="pr-track">
            <i
              style={{ width: value * 100 + '%', background: pass ? 'var(--good)' : 'var(--warn)' }}
            />
            <b style={{ left: limit * 100 + '%' }} />
          </span>
        )}
        <strong>{display}</strong>
        {limit !== undefined && (
          <>
            <span>needs {limit.toFixed(2)}</span>
            <b style={{ color: pass ? 'var(--good)' : 'var(--warn)' }}>{pass ? 'Pass' : 'Fail'}</b>
          </>
        )}
      </div>
    )
  }
  return (
    <>
      {score('title', 'Title', scores.title)}
      {score('location', 'Location', scores.location)}
      {scores.focuses?.length ? (
        scores.focuses.map((f, i) => (
          <div key={i}>
            {score('focus', scores.focuses!.length > 1 ? 'Focus ' + (i + 1) : 'Focus', f.score)}
            <div className="pr-detail">
              {f.centres_on}
              {f.is_not && (
                <details>
                  <summary>Excludes</summary>
                  {f.is_not}
                </details>
              )}
            </div>
          </div>
        ))
      ) : (
        <div className="pr-detail">Focus · Not asked</div>
      )}
      {today && (scores.focuses?.length ?? 0) > 1 && <small>One passing Focus is enough.</small>}
    </>
  )
}

export function ScreeningPanel({ p, screen }: { p: JobPostingRead; screen?: Screening }) {
  const runs = screen?.runs ?? []
  const latest = runs[0]
  const lastDone = runs.find((r) => r.status === 'done')
  return (
    <section className="pr-screen">
      <div className="pr-line">
        <h3>Screening</h3>
        <Outcome p={p} />
      </div>
      {p.source === 'manual' ? (
        <p>Manual Entries bypass Screening.</p>
      ) : (
        <>
          {p.screening_scores && (
            <>
              <div className="pr-target">
                Target Title · <strong>{p.matched_target_title ?? 'No match'}</strong>
              </div>
              {screen && <div className="pr-caption">Scores against today’s thresholds</div>}
              <Scores scores={p.screening_scores} today={screen?.today} />
              {lastDone?.focus_only && (
                <div className="pr-detail">Focus only · Title and location carried forward.</div>
              )}
            </>
          )}
          {p.focus_check_due && <p>Waiting for a Focus check.</p>}
          {!p.description && p.screened_in === false && !p.screening_failed.length && (
            <p>No description to check for Focus.</p>
          )}

          {latest && latest.status !== 'done' && (
            <p>
              Latest run · {latest.status} {latest.reason}
            </p>
          )}
          {runs.length > 0 && (
            <details className="pr-history">
              <summary>Screening history ({runs.length})</summary>
              <p className="pr-detail">Stored outcomes. Thresholds at the time weren’t recorded.</p>
              {runs.map((run, i) => (
                <section className="pr-run" key={i}>
                  <strong>
                    {run.outcome === null
                      ? run.status
                      : run.outcome
                        ? 'Screened in'
                        : 'Screened out'}
                  </strong>
                  <div className="pr-detail">
                    {new Date(run.at).toLocaleString()} · {run.model ?? 'No model recorded'}
                  </div>
                  {run.reason && <p role="alert">{run.reason}</p>}
                  {run.focus_only && <div>Focus only · Title and location retained</div>}
                  {run.scores && (
                    <>
                      <div>Target Title · {run.target ?? 'No match'}</div>
                      <Scores scores={run.scores} />
                    </>
                  )}
                </section>
              ))}
            </details>
          )}
        </>
      )}
    </section>
  )
}
