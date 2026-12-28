import type {
  DealBreakerVerdictRead,
  EvaluationRead,
  EvidenceMatch,
  JobPostingDetailRead,
} from '../api/types.gen'
import { type Highlight, type HighlightKind, quoteKey } from '../Highlighted'

export const VERDICTS: Record<DealBreakerVerdictRead['verdict'], string> = {
  clear: 'Clear',
  violated: 'Violated',
  unknown: 'Unknown',
}

/** The current Evaluation among a posting's runs, the latest first: the latest done one. */
export function currentOf(runs: EvaluationRead[]): EvaluationRead | undefined {
  return runs.find((run) => run.status === 'done')
}

/** The latest of a posting's runs, the latest first; one that was skipped does not count. */
export function latestOf(runs: EvaluationRead[]): EvaluationRead | undefined {
  return runs.find((run) => run.status !== 'skipped')
}

/** How the posting's text, as the page has it, stands to its current Evaluation: the text that
 * was `judged`, one that `changed` since, or `unknown` while one of the two, which are read
 * apart, is behind the other. */
export function textOf(
  posting: JobPostingDetailRead,
  current: EvaluationRead,
): 'judged' | 'changed' | 'unknown' {
  // Read together with the text, unlike the Evaluation itself
  const judged = posting.evaluation
  if (judged?.id !== current.id) return current.outdated ? 'changed' : 'unknown'
  return judged.outdated || current.outdated ? 'changed' : 'judged'
}

/** What a quote is a quote of: a verdict or a flag of the Evaluation. */
export const verdictKey = (verdict: DealBreakerVerdictRead) => `verdict${verdict.deal_breaker_id}`
export const flagKey = (colour: 'red' | 'green', index: number) => `${colour}${index}`

/**
 * Every quote of a done Evaluation, with the key that ties it to its place on the page.
 * Positions are in the posting's text as it was evaluated: only for that text.
 */
function highlightsOf(evaluation: EvaluationRead): Highlight[] {
  const highlights: Highlight[] = []
  const add = (key: string, kind: HighlightKind, label: string, matches: EvidenceMatch[]) =>
    matches.forEach((match, index) =>
      highlights.push({ key: quoteKey(key, index), kind, label, match }),
    )
  for (const verdict of evaluation.deal_breaker_verdicts) {
    const label = `${VERDICTS[verdict.verdict]}: ${verdict.deal_breaker_text}`
    add(verdictKey(verdict), verdict.verdict, label, verdict.evidence_matches)
  }
  evaluation.red_flags.forEach((flag, index) =>
    add(flagKey('red', index), 'red', `Red flag: ${flag.point}`, flag.evidence_matches),
  )
  evaluation.green_flags.forEach((flag, index) =>
    add(flagKey('green', index), 'green', `Green flag: ${flag.point}`, flag.evidence_matches),
  )
  return highlights
}

/** The quotes that have a place in the text the page has: none unless it is the text that was
 * judged, nor those of a company's name that it no longer has. */
export function placedHighlights(
  posting: JobPostingDetailRead,
  current: EvaluationRead,
): Highlight[] {
  if (textOf(posting, current) !== 'judged') return []
  const renamed = posting.evaluation?.quotes_former_company
  return highlightsOf(current).filter((each) => !(renamed && each.match.field === 'company'))
}
