import { useQuery } from '@tanstack/react-query'
import { getScreeningOptions } from './api/@tanstack/react-query.gen'
import type { ScreeningRead } from './api/types.gen'
import { sectionHref } from './settings/sections'

// How often the banner looks again: postings arrive with every pull of a board
const REFRESH_MS = 30_000

/** Above every page while pulled postings wait unscreened because Screening cannot run: no
 * Google key, or no Screening Rules to screen by. Nothing otherwise. */
export function ScreeningBanner() {
  const screening = useQuery({ ...getScreeningOptions(), refetchInterval: REFRESH_MS })
  const why = screening.data && blocked(screening.data)
  if (!screening.data || !why) return null
  return (
    <div className="wait-banners">
      <section className="wait-banner" role="status" aria-label="Screening cannot run">
        <p>
          <strong>{why}</strong> {waiting(screening.data.waiting)} They are kept unscreened, and
          none is screened by keywords instead.
        </p>
        <div className="actions">
          <a
            href={
              screening.data.has_google_key ? '#/screening-rules' : sectionHref('accounts')
            }
          >
            {screening.data.has_google_key ? 'Save Screening Rules' : 'Add a Google key'}
          </a>
        </div>
      </section>
    </div>
  )
}

function blocked(screening: ScreeningRead): string | null {
  if (screening.waiting === 0) return null
  if (!screening.has_google_key)
    return "Postings are not screened without a Google key: Screening runs on Google's Gemini Decisions API."
  if (!screening.has_rules)
    return 'Postings are not screened until your Screening Rules name a Target Title and an Acceptable Location.'
  return null
}

function waiting(count: number): string {
  return count === 1 ? '1 posting waits.' : `${count} postings wait.`
}
