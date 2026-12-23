import type { CallStep } from './api/types.gen'

/** The steps whose calls are recorded, as the usage and costs tables name them. */
export const STEP_NAMES: Record<CallStep, string> = {
  extraction: 'Extraction',
  evaluation: 'Evaluation',
  cover_letter: 'Cover Letter',
  location_search_words: 'Location search words',
  screening: 'Screening',
  board_check: 'Board check',
}
