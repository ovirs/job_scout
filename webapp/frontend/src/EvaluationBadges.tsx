import type { EvaluationRead } from './api/types.gen'
import { Badge, type Tone } from './Badge'

export type Recommendation = NonNullable<EvaluationRead['recommendation']>

export const RECOMMENDATIONS: Record<Recommendation, string> = {
  apply: 'Apply',
  maybe: 'Maybe',
  skip: 'Skip',
}

const RECOMMENDATION_TONES: Record<Recommendation, Tone> = {
  apply: 'good',
  maybe: 'warn',
  skip: 'bad',
}

/** An Evaluation under way, as the lists of postings say it. */
export const UNDER_WAY_LABELS = {
  queued: 'Evaluation queued',
  running: 'Evaluating…',
  waiting: 'Evaluation waiting',
}

export function RecommendationBadge({ recommendation }: { recommendation: Recommendation }) {
  return <Badge tone={RECOMMENDATION_TONES[recommendation]}>{RECOMMENDATIONS[recommendation]}</Badge>
}

/** The score out of 10, uncoloured: it only orders postings, the recommendation judges them. */
export function ScoreBadge({ score }: { score: number }) {
  return <Badge>Score {score}/10</Badge>
}
