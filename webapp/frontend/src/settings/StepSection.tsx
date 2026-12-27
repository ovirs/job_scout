import { useQuery } from '@tanstack/react-query'
import { getLlmUsageOptions } from '../api/@tanstack/react-query.gen'
import { callCount, costText, dollars } from '../ModelPrices'
import { Loading } from '../Waiting'
import { spentThisMonth, STEP_OF_STAGE } from './overview'
import { Field } from './pieces'
import { SECTION_NAMES } from './sections'
import { StageSwitch } from './StageSwitch'
import { StepDefault } from './StepDefault'
import { SWITCH_OF_SECTION } from './switches'

type StepStage = keyof typeof STEP_OF_STAGE

/** What each stage does, and the User Inputs it goes by. */
const ABOUT: Record<StepStage, { does: string; goesBy: [href: string, name: string][] }> = {
  read: {
    does:
      'Reads the salary, technologies and other facts out of a posting that screened in, or of ' +
      'a Clipping you paste.',
    goesBy: [],
  },
  evaluate: {
    does: 'Judges a posting against your Career Profile, Deal Breakers and Preferences.',
    goesBy: [
      ['#/career-profile', 'Career Profile'],
      ['#/deal-breakers', 'Deal Breakers'],
      ['#/preferences', 'Preferences'],
    ],
  },
  write: {
    does: 'Drafts a Cover Letter when you ask for one, never by itself.',
    goesBy: [
      ['#/career-profile', 'Career Profile'],
      ['#/writing-guide', 'Writing Guide'],
    ],
  },
}

/** A stage that is one step: its default model, what it goes by and what it cost. */
export function StepSection({ stage }: { stage: StepStage }) {
  const { does, goesBy } = ABOUT[stage]
  return (
    <>
      <h3>{SECTION_NAMES[stage]}</h3>
      <p className="hint">{does}</p>
      {/* Writing has none: it never runs by itself */}
      {stage !== 'write' && <StageSwitch key={stage} stage={SWITCH_OF_SECTION[stage]} />}
      <Field label="Default model" say="A run takes it when it is queued">
        <StepDefault step={STEP_OF_STAGE[stage]} />
        <p className="hint">
          A run never switches to another model on its own. One you start yourself can take another,
          picked beside its button.
        </p>
      </Field>
      {goesBy.length > 0 && (
        <Field label="What it goes by">
          <div className="actions">
            {goesBy.map(([href, name]) => (
              <a key={href} href={href}>
                {name}
              </a>
            ))}
          </div>
        </Field>
      )}
      <Field label="This month">
        <StageCost stage={stage} />
      </Field>
    </>
  )
}

function StageCost({ stage }: { stage: StepStage }) {
  const usage = useQuery(getLlmUsageOptions())
  if (usage.isPending) return <Loading />
  if (usage.isError) return <p role="alert">Could not load this month's usage.</p>
  const spent = spentThisMonth(usage.data, stage)
  const priced = spent.calls - spent.unknown_cost_calls
  return (
    <p>
      {costText(spent)} for {callCount(spent)}
      {spent.cost !== null && priced > 1 && `, about ${dollars(spent.cost / priced, 4)} each`}.{' '}
      <a href="#/costs">Costs</a> shows where it went, and past months.
    </p>
  )
}
