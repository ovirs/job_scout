import type { ReactNode } from 'react'
import type { WatchlistCompanyRead } from '../api/types.gen'
import { Badge } from '../Badge'

/** How the last pull of a company's board went, when it did not go well. */
const PULL_BADGES = {
  ok: null,
  failed: <Badge tone="bad">Last pull failed</Badge>,
  rate_limited: <Badge tone="warn">Last pull rate limited</Badge>,
  unchecked: <Badge tone="warn">Board not checked yet</Badge>,
} satisfies Record<NonNullable<WatchlistCompanyRead['last_pull_status']>, ReactNode>

/** Only what is out of the ordinary: a company pulled without trouble gets no badge. */
export function StateBadges({ company }: { company: WatchlistCompanyRead }) {
  if (company.status === 'broken') return <Badge tone="bad">Broken</Badge>
  if (company.status !== 'active') return null
  if (company.last_pull_status === null) return <Badge tone="warn">Not pulled yet</Badge>
  return PULL_BADGES[company.last_pull_status]
}
