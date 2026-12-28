import type { PostingCallRead, PostingCostsRead } from '../api/types.gen'
import { Badge } from '../Badge'
import { PROVIDER_NAMES, modelLabel } from '../ModelChoiceFields'
import { callCount, costText } from '../ModelPrices'
import { STEP_NAMES } from '../steps'
import { Loading } from '../Waiting'
import { When } from './EvaluationHistory'
import { Fold } from './Fold'
import { Stale } from './Stale'

type Step = PostingCostsRead['steps'][number]

/** What the app spent on the posting: every recorded LLM call about it, under its step. They are
 * calls, not runs: one run may make several, and a call does not say which made it. */
export function Costs({
  costs,
  isStale,
}: {
  costs: PostingCostsRead | null | undefined // undefined while they load, null when that failed
  isStale: boolean // whether they could not be refreshed since
}) {
  return (
    <Fold
      title="Cost"
      glance={
        costs && (
          <span className="hint">
            {costs.total.calls === 0 ? 'No recorded calls' : costText(costs.total)}
          </span>
        )
      }
    >
      {isStale && <Stale what="the costs" />}
      {costs === undefined && <Loading label="Loading the costs…" />}
      {costs === null && <p role="alert">Could not load the costs.</p>}
      {costs && (
        <>
          {costs.total.calls === 0 && <p>No LLM calls are recorded for this posting.</p>}
          {costs.steps.map((each) => (
            <StepCalls key={each.step} step={each} />
          ))}
          <p className="hint">
            Only recorded calls count: calls from before the app kept usage, and calls that got no
            answer, are not in it.
          </p>
        </>
      )}
    </Fold>
  )
}

function StepCalls({ step: { step, subtotal, calls } }: { step: Step }) {
  return (
    <>
      <h4>
        {STEP_NAMES[step]}{' '}
        <span className="hint">
          {costText(subtotal)} · {callCount(subtotal)}
        </span>
      </h4>
      <ol className="runs" aria-label={`${STEP_NAMES[step]} calls`}>
        {calls.map((call) => (
          <li key={call.id}>
            <div className="badges">
              <When at={call.called_at} />
              <span>{costOfCall(call)}</span>
              {call.outcome !== 'ok' && <Badge tone="bad">Failed</Badge>}
            </div>
            <p className="hint">
              {/* Screening's models take no effort */}
              {step === 'screening'
                ? `${PROVIDER_NAMES[call.provider]} ${call.model}`
                : modelLabel(call.provider, call.model, call.effort)}
            </p>
          </li>
        ))}
      </ol>
    </>
  )
}

function costOfCall({ cost }: PostingCallRead): string {
  return costText({ cost, unknown_cost_calls: cost === null ? 1 : 0 })
}
