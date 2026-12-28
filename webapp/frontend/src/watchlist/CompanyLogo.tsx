import { useState } from 'react'
import type { WatchlistCompanyRead } from '../api/types.gen'

/** The company's logo, or its initials when it has none or the image does not load, in a box of
    one size either way. It stands beside the name, so it says nothing to a screen reader. */
export function CompanyLogo({ company }: { company: WatchlistCompanyRead }) {
  const { logo_url: url, company_name: name } = company
  const [broken, setBroken] = useState<string | null>(null) // another image may load
  if (url === null || url === broken) {
    return (
      <span className="company-logo" aria-hidden="true">
        {initials(name)}
      </span>
    )
  }
  return (
    <span className="company-logo is-image">
      <img src={url} alt="" onError={() => setBroken(url)} />
    </span>
  )
}

/** The first letter or digit of the name's first two words. */
function initials(name: string): string {
  const words = name.match(/[\p{L}\p{N}][\p{L}\p{N}\p{M}'’]*/gu) ?? []
  return words
    .slice(0, 2)
    .map((word) => String.fromCodePoint(word.codePointAt(0)!))
    .join('')
    .toUpperCase()
}
