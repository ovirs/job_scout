import type { SwitchedStage } from '../api/types.gen'
import type { Stage } from './sections'

/** The automatic stages that can be switched off, by the section of Settings with the switch. */
export const SWITCH_OF_SECTION = {
  screen: 'screening',
  read: 'extraction',
  evaluate: 'evaluation',
} as const satisfies Partial<Record<Stage, SwitchedStage>>

/** The section with each stage's switch. */
export const SECTION_OF_SWITCH: Record<SwitchedStage, Stage> = {
  screening: 'screen',
  extraction: 'read',
  evaluation: 'evaluate',
}

/** In the order a posting passes them. */
export const SWITCHED_STAGES: SwitchedStage[] = ['screening', 'extraction', 'evaluation']

export const SWITCH_NAMES: Record<SwitchedStage, string> = {
  screening: 'Screening',
  extraction: 'Extraction',
  evaluation: 'Evaluation',
}
