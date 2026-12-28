import type {
  CheckedFlag,
  DealBreakerVerdictRead,
  EvaluationRead,
  JobPostingDetailRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { flagKey, textOf, verdictKey } from './evaluations'
import { type Evidence, Quotes } from './Evidence'
import { Fold } from './Fold'
import { Stale } from './Stale'

/** What the Evaluation found, but for the violated Deal Breakers, which stand beside its
 * recommendation: what is left to check, the flags and the Deal Breakers that are clear. */
export function Findings({
  posting,
  evaluation,
  isStale,
  evidence,
}: {
  posting: JobPostingDetailRead
  evaluation: EvaluationRead
  isStale: boolean // whether it could not be refreshed since
  evidence: Evidence
}) {
  const { to_check: toCheck, red_flags: red, green_flags: green } = evaluation
  const having = (verdict: DealBreakerVerdictRead['verdict']) =>
    evaluation.deal_breaker_verdicts.filter((each) => each.verdict === verdict)
  const clear = having('clear')
  const violated = having('violated').length

  return (
    <Fold
      title="Flags & Deal Breakers"
      glance={
        <span className="badges">
          {toCheck.length > 0 && <Badge tone="warn">{toCheck.length} to check</Badge>}
          {red.length > 0 && <Badge tone="bad">{red.length} red</Badge>}
          {green.length > 0 && <Badge tone="good">{green.length} green</Badge>}
        </span>
      }
    >
      {isStale && <Stale what="the Evaluations" />}
      {textOf(posting, evaluation) === 'changed' && (
        <p className="hint">
          Its quotes are not highlighted, since the posting no longer reads as it did.
        </p>
      )}
      {toCheck.length > 0 && (
        <>
          <h4>To check</h4>
          <ul className="verdicts">
            {toCheck.map((verdict) => (
              <Verdict key={verdict.deal_breaker_id} verdict={verdict} evidence={evidence} />
            ))}
          </ul>
        </>
      )}
      <Flags title="Red flags" colour="red" flags={red} evidence={evidence} />
      <Flags title="Green flags" colour="green" flags={green} evidence={evidence} />
      {violated > 0 && (
        <p className="hint">
          {violated === 1 ? 'The violated Deal Breaker is' : 'The violated Deal Breakers are'}{' '}
          above, under Evaluation.
        </p>
      )}
      {clear.length > 0 && (
        <details>
          <summary>Clear Deal Breakers ({clear.length})</summary>
          <ul className="verdicts">
            {clear.map((verdict) => (
              <Verdict key={verdict.deal_breaker_id} verdict={verdict} evidence={evidence} />
            ))}
          </ul>
        </details>
      )}
      {evaluation.deal_breaker_verdicts.length + red.length + green.length === 0 && (
        <p>No flags, and no Deal Breakers to judge the posting by.</p>
      )}
    </Fold>
  )
}

/** One Deal Breaker, word for word, with why it came to its verdict. */
function Verdict({ verdict, evidence }: { verdict: DealBreakerVerdictRead; evidence: Evidence }) {
  return (
    <li>
      {verdict.explanation}
      <div className="hint">Deal Breaker: {verdict.deal_breaker_text}</div>
      {verdict.evidence.length > 0 && (
        <details>
          <summary>Quotes ({verdict.evidence.length})</summary>
          <Quotes passages={verdict.evidence} quoteOf={verdictKey(verdict)} evidence={evidence} />
        </details>
      )}
    </li>
  )
}

function Flags({
  title,
  colour,
  flags,
  evidence,
}: {
  title: string
  colour: 'red' | 'green'
  flags: CheckedFlag[]
  evidence: Evidence
}) {
  if (flags.length === 0) return null
  return (
    <>
      <h4>{title}</h4>
      <ul className={`flags ${colour}`}>
        {flags.map((flag, index) => (
          <li key={index}>
            <details>
              <summary>
                {flag.point}{' '}
                <span className="hint">
                  ({flag.evidence.length === 1 ? '1 quote' : `${flag.evidence.length} quotes`})
                </span>
              </summary>
              <Quotes passages={flag.evidence} quoteOf={flagKey(colour, index)} evidence={evidence} />
            </details>
          </li>
        ))}
      </ul>
    </>
  )
}
