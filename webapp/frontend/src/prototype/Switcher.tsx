// PROTOTYPE (#214), throwaway. The floating bar that flips between the variants.
import { useEffect } from 'react'
import { scenario } from './store'

export const VARIANTS = {
  now: 'Today’s page',
  A: 'Areas with a sub-navigation',
  B: 'Along the pipeline',
  C: 'One searchable sheet',
  D: 'Settings where they apply',
} as const
export type Variant = keyof typeof VARIANTS
const KEYS = Object.keys(VARIANTS) as Variant[]

const asked = new URLSearchParams(window.location.search).get('variant') as Variant
export const variant: Variant = KEYS.includes(asked) ? asked : 'B'

/** B's Accounts, drawn in two ways. */
const params = new URLSearchParams(window.location.search)
export const accountsAs: 'panels' | 'rows' = params.get('accounts') === 'panels' ? 'panels' : 'rows'

/** Goes to another variant or data set, from the start of Settings. */
function go(changes: Record<string, string>) {
  const url = new URL(window.location.href)
  for (const [name, value] of Object.entries(changes)) url.searchParams.set(name, value)
  if (changes.variant) url.hash = '#/settings'
  if (changes.accounts) url.hash = '#/settings/accounts'
  window.location.assign(url)
}

export function PrototypeSwitcher() {
  const at = KEYS.indexOf(variant)
  const step = (by: number) => go({ variant: KEYS[(at + by + KEYS.length) % KEYS.length]! })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey || (e.target as HTMLElement).closest('input, select, textarea, [contenteditable]')) return
      if (e.key === 'ArrowLeft') step(-1)
      if (e.key === 'ArrowRight') step(1)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  if (!import.meta.env.DEV) return null
  return (
    <div className="proto-bar" role="toolbar" aria-label="Prototype">
      <button type="button" aria-label="Previous variant" onClick={() => step(-1)}>
        ←
      </button>
      <strong>
        {variant === 'now' ? '' : `${variant} · `}
        {VARIANTS[variant]}
      </strong>
      <button type="button" aria-label="Next variant" onClick={() => step(1)}>
        →
      </button>
      {variant === 'B' && (
        <button type="button" onClick={() => go({ accounts: accountsAs === 'rows' ? 'panels' : 'rows' })}>
          Accounts: {accountsAs === 'rows' ? 'rows' : 'panels'}
        </button>
      )}
      <button type="button" className="proto-data" onClick={() => go({ data: scenario === 'busy' ? 'quiet' : 'busy' })}>
        Data: {scenario === 'busy' ? 'a busy month' : 'a quiet month'}
      </button>
    </div>
  )
}
