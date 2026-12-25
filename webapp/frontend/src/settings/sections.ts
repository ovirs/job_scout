/** The stages a posting travels through, in order: each a section of Settings. */
export const STAGES = ['discover', 'screen', 'read', 'evaluate', 'write'] as const

export type Stage = (typeof STAGES)[number]

/** A section of Settings: a stage, or what the stages share. */
export type Section = Stage | 'accounts' | 'models'

export const SECTION_NAMES: Record<Section, string> = {
  discover: 'Discover',
  screen: 'Screen',
  read: 'Read',
  evaluate: 'Evaluate',
  write: 'Write',
  accounts: 'Accounts',
  models: 'Models and prices',
}

export const SETTINGS_HREF = '#/settings'

export function sectionHref(section: Section): string {
  return `${SETTINGS_HREF}/${section}`
}

/** The section an address opens: Discover for Settings itself and for a section there is none
 * of. Null for an address outside Settings. */
export function sectionAt(hash: string): Section | null {
  if (hash === SETTINGS_HREF) return 'discover'
  if (!hash.startsWith(`${SETTINGS_HREF}/`)) return null
  const name = hash.slice(SETTINGS_HREF.length + 1)
  return Object.hasOwn(SECTION_NAMES, name) ? (name as Section) : 'discover'
}
