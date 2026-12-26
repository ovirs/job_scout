import type { ActivityState, Look, RunStep, StageCountsRead, StageStep } from '../api/types.gen'
import type { Tone } from '../Badge'

export const RUN_STEPS: Record<RunStep, string> = {
  board_check: 'Board check',
  screening: 'Screening',
  extraction: 'Extraction',
  evaluation: 'Evaluation',
  clipping: 'Manual Entry extraction',
  cover_letter: 'Cover Letter',
  location_search_words: 'Location search words',
}

export const LOOKS: Record<Look, string> = {
  queue_screening: 'Screening look',
  queue_pipeline_work: 'Extraction and Evaluation look',
}

/** How it all stands, in a sentence. */
export const STATES: Record<ActivityState, { tone: Tone; headline: string }> = {
  worker_not_running: { tone: 'bad', headline: 'The worker is not running' },
  not_looking_for_work: { tone: 'bad', headline: 'New work is not being looked for' },
  working_some_held: { tone: 'warn', headline: 'Working, with some work held' },
  working: { tone: 'good', headline: 'Working' },
  idle_some_held: { tone: 'warn', headline: 'Idle, with some work held' },
  idle: { tone: 'good', headline: 'Idle: nothing left to do' },
}

/** A card under which everything narrows to it: a stage of the worker's, or one of the ETL's. */
export type Card = StageStep | 'discovery' | 'pulls'

export const n = (value: number) => value.toLocaleString()
export const plural = (value: number, one: string, many = `${one}s`) =>
  `${n(value)} ${value === 1 ? one : many}`

export const todo = (counts: StageCountsRead) =>
  counts.due + counts.queued + counts.running + counts.waiting

/** A length of time, such as "4.2 s" or "14 min". */
export function length(seconds: number): string {
  if (seconds < 9.95) return `${seconds.toFixed(1)} s`
  if (seconds < 90) return `${Math.round(seconds)} s`
  if (seconds < 90 * 60) return `${Math.round(seconds / 60)} min`
  if (seconds < 36 * 3600) return `${Math.round(seconds / 3600)} h`
  return `${Math.round(seconds / 86400)} days`
}

/** Seconds between two of the API's times; never negative, since what is read a moment after the
 * page may be newer than it. */
export const secondsBetween = (from: string, to: string) =>
  Math.max(0, (Date.parse(to) - Date.parse(from)) / 1000)

/** How long since then, in whole units: "4 s", "14 min". */
export function lasted(asOf: string, then: string): string {
  const seconds = Math.round(secondsBetween(then, asOf))
  return seconds < 10 ? `${seconds} s` : length(seconds)
}

/** The time of day, with the day when it is not the page's own. */
export function clock(time: string, asOf: string): string {
  const at = new Date(time)
  const ofDay = at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  return at.toDateString() === new Date(asOf).toDateString() ? ofDay : `${ofDay} on ${dayOf(at)}`
}

export const dayAndClock = (time: string) =>
  `${dayOf(new Date(time))}, ${new Date(time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`

const dayOf = (at: Date) =>
  at.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })
