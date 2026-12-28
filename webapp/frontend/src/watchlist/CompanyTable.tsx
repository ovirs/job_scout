import { Fragment } from 'react'
import type { WatchlistCompanyRead } from '../api/types.gen'
import { CompanyLogo } from './CompanyLogo'
import { StateBadges } from './StateBadges'
import { COLUMNS, companies, count, firstOrder, PAGE_SIZES, type Sort, type View } from './view'

/** The companies on the page, with the numbers worth comparing them by; every column sorts. */
export function CompanyTable({
  items,
  openId,
  view,
  busy,
  onOpen,
  onSort,
}: {
  items: WatchlistCompanyRead[]
  openId: number | undefined
  view: View
  busy: boolean // the next page is still loading
  onOpen: (id: number) => void
  onSort: (changes: Pick<View, 'sort' | 'order'>) => void
}) {
  const { sort, order } = view
  const other = order === 'asc' ? 'desc' : 'asc'
  const sortBy = (next: Sort) => onSort({ sort: next, order: next === sort ? other : firstOrder(next) })
  return (
    <div className="company-table" aria-busy={busy}>
      <table aria-label="Companies">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th
                key={column.sort}
                scope="col"
                aria-sort={sort === column.sort ? (order === 'asc' ? 'ascending' : 'descending') : undefined}
              >
                <button type="button" onClick={() => sortBy(column.sort)}>
                  {column.label}
                  {sort === column.sort && <span aria-hidden="true">{order === 'asc' ? '↑' : '↓'}</span>}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((company) => (
            <Row
              key={company.id}
              company={company}
              open={company.id === openId}
              onOpen={() => onOpen(company.id)}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Row({
  company,
  open,
  onOpen,
}: {
  company: WatchlistCompanyRead
  open: boolean
  onOpen: () => void
}) {
  const { active, screened_in, recommended } = company.stats
  return (
    <tr className={open ? 'open' : undefined} onClick={onOpen}>
      <th scope="row">
        <div className="company-name">
          <CompanyLogo url={company.logo_url} name={company.company_name} />
          <div>
            <button type="button" aria-current={open || undefined}>
              {company.company_name}
            </button>{' '}
            <StateBadges company={company} />
          </div>
        </div>
      </th>
      {company.status === 'rejected_by_discovery' ? (
        <td colSpan={3} className="hint">
          Rejected by discovery
        </td>
      ) : (
        [active, screened_in, recommended].map((n, column) => (
          <td key={column} className={n === 0 ? 'zero' : undefined}>
            {count(n)}
          </td>
        ))
      )}
    </tr>
  )
}

export function Pager({
  at,
  size,
  total,
  onMove,
}: {
  at: number
  size: number
  total: number
  onMove: (changes: Partial<View>) => void
}) {
  const last = Math.max(1, Math.ceil(total / size))
  // The first, the last and those around this one, with a gap where some are left out
  const shown = [...new Set([1, at - 1, at, at + 1, last])]
    .filter((page) => page >= 1 && page <= last)
    .sort((a, b) => a - b)
  function go(page: number) {
    onMove({ page })
    window.scrollTo(0, 0)
  }
  return (
    <nav className="pager" aria-label="Pages">
      <span>
        {count((at - 1) * size + 1)} to {count(Math.min(at * size, total))} of {companies(total)}
      </span>
      <label className="inline">
        Per page
        <select value={size} onChange={(event) => onMove({ size: Number(event.target.value), page: 1 })}>
          {PAGE_SIZES.map((each) => (
            <option key={each}>{each}</option>
          ))}
        </select>
      </label>
      <span className="actions">
        <button type="button" disabled={at === 1} onClick={() => go(at - 1)}>
          Previous
        </button>
        {shown.map((page, i) => (
          <Fragment key={page}>
            {i > 0 && page - shown[i - 1]! > 1 && <span className="hint">…</span>}
            <button
              type="button"
              aria-label={`Page ${page}`}
              aria-current={page === at ? 'page' : undefined}
              onClick={() => go(page)}
            >
              {page}
            </button>
          </Fragment>
        ))}
        <button type="button" disabled={at === last} onClick={() => go(at + 1)}>
          Next
        </button>
      </span>
    </nav>
  )
}
