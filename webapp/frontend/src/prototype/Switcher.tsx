// PROTOTYPE (#256), throwaway. The floating bar that flips between the variants, and between
// the seeded data and the same data with states it has none of.
import { useEffect } from 'react'
import { setParams, useParam } from './store'

export const VARIANTS = {
  now: 'Today’s page',
  A: 'Table, numbered pages',
  D: 'A’s table with B’s company view',
  B: 'List and company, endless scroll',
  C: 'By outcome, show more',
} as const
export type Variant = keyof typeof VARIANTS
const KEYS = Object.keys(VARIANTS) as Variant[]

export function useVariant(): Variant {
  const asked = useParam('variant') as Variant
  return KEYS.includes(asked) ? asked : 'A'
}

export function PrototypeSwitcher() {
  const variant = useVariant()
  const rare = useParam('data') === 'rare'
  const step = (by: number) => {
    setParams({ variant: KEYS[(KEYS.indexOf(variant) + by + KEYS.length) % KEYS.length]! })
    window.scrollTo(0, 0)
  }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey || e.ctrlKey || e.metaKey) return
      if ((e.target as HTMLElement).closest('input, select, textarea, [contenteditable]')) return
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
      {variant !== 'now' && (
        <button type="button" onClick={() => setParams({ data: rare ? null : 'rare' })}>
          Data: {rare ? 'with made-up states' : 'real'}
        </button>
      )}
    </div>
  )
}
