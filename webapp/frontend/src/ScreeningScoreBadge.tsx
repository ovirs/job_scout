import type { ScreeningQuestion } from './api/types.gen'
import { Badge } from './Badge'

/** The Screening questions, as the user reads them, in the order asked. */
export const QUESTIONS: Record<ScreeningQuestion, string> = {
  title: 'Title',
  location: 'Location',
  focus: 'Focus',
}

/** One Screening Score; one that failed says the threshold it needed. */
export function ScreeningScoreBadge({
  question,
  about,
  score,
  needs,
}: {
  question: ScreeningQuestion
  about?: string // what a Focus centres on
  score: number
  needs?: number
}) {
  return (
    <Badge tone={needs === undefined ? 'neutral' : 'warn'}>
      {QUESTIONS[question]}
      {about && `: ${about}`} {score.toFixed(2)}
      {needs !== undefined && `, needs ${needs.toFixed(2)}`}
    </Badge>
  )
}
