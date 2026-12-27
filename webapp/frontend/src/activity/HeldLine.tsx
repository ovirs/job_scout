import type { StageRead, StageStep, SwitchedStage, WaitRead } from '../api/types.gen'
import { day } from '../CapNotices'
import { PROVIDER_NAMES } from '../ModelChoiceFields'
import { sectionHref } from '../settings/sections'
import { SECTION_OF_SWITCH, SWITCH_NAMES } from '../settings/switches'
import { TryAgain } from '../TryAgain'
import { clock, lasted, plural, RUN_STEPS } from './words'

/** What holds work: why, since when, how many postings, and what releases them. A refused
 * account can be tried again from here, as from the banner this page goes without. */
export function HeldLine({ wait, asOf }: { wait: WaitRead; asOf: string }) {
  return (
    <div className="held-line">
      <strong>{waitHeadline(wait)}</strong> for {lasted(asOf, wait.since)}. {holds(wait)}{' '}
      <Release wait={wait} asOf={asOf} />
      {wait.detail && <small>{wait.detail}</small>}
      {wait.reason === 'account' && <TryAgain wait={wait} />}
    </div>
  )
}

/** A stage switched off holds work, its own or that of a later stage shown, `at`: how many
 * postings, and where to switch it on. */
export function SwitchedOffLine({
  off,
  stages,
  at,
}: {
  off: SwitchedStage
  stages: StageRead[]
  at: StageStep | null // null for all work
}) {
  const held = stages
    .filter((stage) => stage.step === off)
    .flatMap((stage) => [stage.first_runs, stage.ongoing])
    .reduce((sum, counts) => sum + counts.due + counts.waiting, 0)
  const before = at !== null && at !== off ? ` before ${RUN_STEPS[at]}` : ''
  return (
    <div className="held-line">
      <strong>{SWITCH_NAMES[off]} is switched off in Settings</strong>.{' '}
      {held === 0 ? 'Holds no posting yet.' : `Holds ${plural(held, 'posting')}${before}.`} Released
      once you <a href={sectionHref(SECTION_OF_SWITCH[off])}>switch it on in Settings</a>.
    </div>
  )
}

export function waitHeadline(wait: WaitRead): string {
  const name = wait.model ?? (wait.provider ? PROVIDER_NAMES[wait.provider] : 'First Runs')
  switch (wait.reason) {
    case 'account':
      return `${name} refuses calls because of your account`
    case 'monthly_cap':
      return `${name} reached its Monthly Cap`
    case 'first_run_budget':
      return 'The First Run Budget is used up'
    case 'no_price':
      return `${name} has no price`
  }
}

function holds(wait: WaitRead): string {
  const count = plural(wait.waiting_postings, 'posting')
  if (wait.waiting_postings === 0) return 'Holds no posting yet.'
  switch (wait.reason) {
    case 'monthly_cap':
      return `Holds ${count}, none of them from First Runs.`
    case 'first_run_budget':
      return `Holds ${count}, all from First Runs.`
    default:
      return `Holds ${count}.`
  }
}

function Release({ wait, asOf }: { wait: WaitRead; asOf: string }) {
  switch (wait.reason) {
    case 'account':
      return (
        <>
          Released once a call goes through: add credit, or{' '}
          <a href={sectionHref('accounts')}>save a new key in Settings</a>.
          {wait.next_try_at &&
            (Date.parse(wait.next_try_at) < Date.parse(asOf)
              ? ` The next try was due at ${clock(wait.next_try_at, asOf)}.`
              : ` The next try is at ${clock(wait.next_try_at, asOf)}.`)}
        </>
      )
    case 'monthly_cap':
      return (
        <>
          Released on {wait.resumes_on ? day(wait.resumes_on) : 'the first of next month'} (UTC),
          or once you <a href={sectionHref('accounts')}>raise the cap in Settings</a>.
        </>
      )
    case 'first_run_budget':
      return (
        <>
          Released once you <a href={sectionHref('discover')}>raise the budget in Settings</a>.
        </>
      )
    case 'no_price':
      return (
        <>
          Released once you <a href={sectionHref('models')}>add its price in Settings</a>.
        </>
      )
  }
}
