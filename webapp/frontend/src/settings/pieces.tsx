import type { ReactNode } from 'react'
import { Badge } from '../Badge'

/** One setting of a section: what it is, beside its controls. */
export function Field({
  label,
  say,
  children,
}: {
  label: string
  say?: string
  children: ReactNode
}) {
  return (
    <div className="field" role="group" aria-label={label}>
      <div>
        <strong>{label}</strong>
        {say && <p className="hint">{say}</p>}
      </div>
      <div className="field-controls">{children}</div>
    </div>
  )
}

/** A longer explanation, closed until asked for. */
export function Help({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="help">
      <summary>{label}</summary>
      {children}
    </details>
  )
}

/** How much of a limit is used, as a bar; nothing without a limit. */
export function Meter({ used, limit }: { used: number; limit: number | null }) {
  if (limit === null) return null
  const share = limit === 0 ? 1 : Math.min(1, used / limit)
  const tone = share >= 1 ? 'bad' : share >= 0.8 ? 'warn' : undefined
  return (
    <div className="meter" role="img" aria-label={`${Math.floor(share * 100)}% of the limit`}>
      <span className={tone} style={{ width: `${share * 100}%` }} />
    </div>
  )
}

/** The settings of a stage few need, closed until asked for. Closed, it still says how many of
 * its thresholds, `saved`, differ from those `shipped` for the model. */
export function Advanced<Name extends string>({
  what,
  saved,
  shipped,
  children,
}: {
  what: string
  saved: Record<Name, number>
  shipped: Record<Name, number> | undefined
  children: ReactNode
}) {
  const names = Object.keys(saved) as Name[]
  const changed = shipped ? names.filter((name) => saved[name] !== shipped[name]).length : 0
  return (
    <details className="advanced">
      <summary>
        <strong>Advanced</strong> <span className="hint">{what} ·</span>{' '}
        {changed === 0 ? (
          <span className="hint">None differ from the model's defaults</span>
        ) : (
          <Badge tone="accent">
            {changed} of {names.length} {changed === 1 ? 'differs' : 'differ'} from the model's
            defaults
          </Badge>
        )}
      </summary>
      {children}
    </details>
  )
}
