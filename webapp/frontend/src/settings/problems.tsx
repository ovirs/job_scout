import type { ReactNode } from 'react'
import type { Provider, SearchProvider, Step, SwitchedStage } from '../api/types.gen'
import { CapStopped, day } from '../CapNotices'
import { notSearching, type Overview } from './overview'
import { SECTION_NAMES, type Section, type Stage, sectionHref } from './sections'
import { SECTION_OF_SWITCH, SWITCH_NAMES, SWITCHED_STAGES } from './switches'

/** Something that stops or holds back work now. */
export type Problem = {
  id: string
  /** Bad while the work stops or fails; a warning while it waits and resumes by itself, or
   * was turned off. */
  tone: 'bad' | 'warn'
  title: string
  detail: ReactNode
  /** The stages whose work it stops or holds back. */
  stages: Stage[]
  /** The section that fixes it. */
  fix: Section
  /** The company it is about, if it is about one's account. */
  account?: Provider | SearchProvider
}

const STEP_STAGES: Record<Step, Stage> = {
  extraction: 'read',
  evaluation: 'evaluate',
  cover_letter: 'write',
  location_search_words: 'discover',
}

const STEP_WORK: Record<Step, string> = {
  extraction: 'reading postings',
  evaluation: 'evaluating postings',
  cover_letter: 'writing Cover Letters',
  location_search_words: 'writing search words',
}

/** The steps the app runs by itself. The user starts the others, which no Monthly Cap, budget or
 * missing price holds back. */
const AUTOMATIC_STEPS: Step[] = ['extraction', 'evaluation']

/** Screening, and the check of each board Discover finds, call Google on the screening model. */
const SCREENING_STAGES: Stage[] = ['discover', 'screen']

/** The stages that call the Provider, or only those whose automatic work does. */
function stagesOn(overview: Overview, provider: Provider, automaticOnly: boolean): Stage[] {
  const stages = (overview.defaults ?? [])
    .filter((each) => each.choice?.provider === provider)
    .filter((each) => !automaticOnly || AUTOMATIC_STEPS.includes(each.step))
    .map((each) => STEP_STAGES[each.step])
  return [...new Set([...(provider === 'google' ? SCREENING_STAGES : []), ...stages])]
}

/** Everything that stops or holds back work as the app is set up now: the one place that says
 * so, for the bar's marks, the sections and the rows of Accounts. */
export function problems(overview: Overview): Problem[] {
  return [
    ...switchProblems(overview),
    ...searchProblems(overview),
    ...providerProblems(overview),
    ...modelProblems(overview),
    ...budgetProblems(overview),
  ]
}

/** What each stage switched off holds back: its own work, and what would go on from it. */
const SWITCHED_OFF: Record<SwitchedStage, { detail: string; stages: Stage[] }> = {
  screening: {
    detail: 'Pulled postings wait unscreened. Only those already screened in are read and evaluated.',
    stages: ['screen', 'read', 'evaluate'],
  },
  extraction: {
    detail: 'Postings that screened in wait to be read, and only then are they evaluated.',
    stages: ['read', 'evaluate'],
  },
  evaluation: { detail: 'Postings wait to be evaluated.', stages: ['evaluate'] },
}

function switchProblems({ switches }: Overview): Problem[] {
  if (!switches) return []
  return SWITCHED_STAGES.filter((stage) => !switches[stage]).map((stage) => ({
    id: `off-${stage}`,
    tone: 'warn',
    title: `${SWITCH_NAMES[stage]} is switched off`,
    ...SWITCHED_OFF[stage],
    fix: SECTION_OF_SWITCH[stage],
  }))
}

function searchProblems(overview: Overview): Problem[] {
  const found: Problem[] = []
  const why = notSearching(overview)
  if (why === 'no_key')
    found.push({
      id: 'not-searching',
      tone: 'bad',
      title: 'Discovery makes no searches',
      detail: 'No Search Provider has a key. Start with Serper.',
      stages: ['discover'],
      fix: 'accounts',
    })
  if (why === 'providers_off')
    found.push({
      id: 'not-searching',
      tone: 'warn',
      title: 'Discovery makes no searches',
      detail: 'Every Search Provider with a key is off. Turn one on.',
      stages: ['discover'],
      fix: 'discover',
    })
  if (why === 'atss_off')
    found.push({
      id: 'not-searching',
      tone: 'warn',
      title: 'Discovery makes no searches',
      detail:
        'No ATS is searched. A supported one is once a Pipeline supports it; others once you ' +
        'turn them on.',
      stages: ['discover'],
      fix: 'discover',
    })
  for (const usage of overview.requests ?? []) {
    if (!usage.stopped) continue
    found.push({
      id: `cap-${usage.search_provider}`,
      tone: 'warn',
      title: `${usage.name} reached its Monthly Cap`,
      detail: <CapStopped usage={usage} />,
      stages: ['discover'],
      fix: 'accounts',
      account: usage.search_provider,
    })
  }
  return found
}

function providerProblems(overview: Overview): Problem[] {
  const found: Problem[] = []
  if (overview.screening && !overview.screening.has_google_key)
    found.push({
      id: 'no-google-key',
      tone: 'bad',
      title: 'Screening needs a Google key',
      detail:
        'Without one, pulled postings wait unscreened, and the companies Discovery finds wait ' +
        'to be checked.',
      stages: SCREENING_STAGES,
      fix: 'accounts',
      account: 'google',
    })
  for (const { provider, name, key, cap_resumes_on: resumesOn } of overview.providers ?? []) {
    if (!key) continue
    const wait = overview.waits?.find(
      (each) => each.reason === 'account' && each.provider === provider,
    )
    const refused = overview.models?.providers.find((each) => each.provider === provider)?.refused
    if (wait || refused)
      found.push({
        id: `refused-${provider}`,
        tone: 'bad',
        title: wait
          ? `${name} refuses calls because of your account`
          : `${name} did not accept its key`,
        detail: wait ? wait.detail : refused,
        stages: stagesOn(overview, provider, false),
        fix: 'accounts',
        account: provider,
      })
    if (resumesOn)
      found.push({
        id: `cap-${provider}`,
        tone: 'warn',
        title: `${name} reached its Monthly Cap`,
        detail:
          `Automatic work on it waits, and resumes on ${day(resumesOn)} (UTC), or once you raise ` +
          'or turn off its cap.',
        stages: stagesOn(overview, provider, true),
        fix: 'accounts',
        account: provider,
      })
  }
  return found
}

function modelProblems(overview: Overview): Problem[] {
  const found: Problem[] = []
  for (const { step, choice, problem, unpriced } of overview.defaults ?? []) {
    if (!choice) continue
    if (problem) {
      const noKey = overview.providers?.some(
        (each) => each.provider === choice.provider && !each.key,
      )
      const hidden = overview.models?.providers.some((each) =>
        each.models.some(
          (model) =>
            model.hidden && model.provider === choice.provider && model.id === choice.model,
        ),
      )
      found.push({
        id: `default-${step}`,
        tone: 'bad',
        title: `The default model for ${STEP_WORK[step]} cannot be used`,
        detail: `${problem}. Its runs fail until you ${hidden ? 'offer it again or ' : ''}choose another.`,
        stages: [STEP_STAGES[step]],
        // Only a hidden model can be offered again. One its Provider withdrew, or that no longer
        // takes the effort, is replaced where its stage picks the model
        fix: noKey ? 'accounts' : hidden ? 'models' : STEP_STAGES[step],
        account: noKey ? choice.provider : undefined,
      })
    } else if (unpriced)
      found.push({
        id: `unpriced-${step}`,
        tone: 'warn',
        title: `${choice.model} has no price`,
        detail:
          `Automatic work on ${STEP_WORK[step]} waits: it never calls a model whose cost is ` +
          'unknown. Add its price, or choose another model. Runs you start yourself go ahead.',
        stages: [STEP_STAGES[step]],
        fix: 'models',
      })
  }
  const model = overview.screening?.model
  const price = overview.prices?.prices.find(
    (each) => each.provider === 'google' && each.model === model,
  )
  if (price && price.price === null)
    found.push({
      id: 'unpriced-screening',
      tone: 'warn',
      title: `${price.model} has no price`,
      detail:
        'Screening, and the check of each company Discovery finds, wait: automatic work never ' +
        'calls a model whose cost is unknown.',
      stages: SCREENING_STAGES,
      fix: 'models',
    })
  return found
}

function budgetProblems({ budget }: Overview): Problem[] {
  if (!budget?.reached) return []
  return [
    {
      id: 'first-run-budget',
      tone: 'warn',
      title: 'First Runs used up the First Run Budget',
      detail: 'Their work waits until you raise it or turn it off. Other work goes on.',
      stages: ['discover', 'screen', 'read', 'evaluate'],
      fix: 'discover',
    },
  ]
}

/** What is wrong, and a link to the section that fixes it unless that is where it shows, `at`. */
export function ProblemNotice({ problem, at }: { problem: Problem; at: Section }) {
  return (
    <div className={`problem ${problem.tone}`} role="alert">
      <p>
        <strong>{problem.title}.</strong> {problem.detail}
      </p>
      {problem.fix !== at && (
        <a href={sectionHref(problem.fix)}>Fix in {SECTION_NAMES[problem.fix]}</a>
      )}
    </div>
  )
}
