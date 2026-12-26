// PROTOTYPE (#256), throwaway. A: a dense table. Every stat is a column, every column sorts,
// and numbered pages say exactly where you are. Built for comparing companies.
// D is A with B's company view: the table keeps only the columns worth comparing by, and one
// company is always open beside it, the first in the list until another is picked.
import { Fragment, useState } from 'react'
import { age } from '../age'
import { Loading } from '../Waiting'
import { About, companies, count, Definitions, EntryActions, SearchBox, StateBadges, WatchCompany } from './controls'
import { type Entry, type Group, GROUPS, setParams, type Stat, usePage, useParam } from './store'
import { Company } from './VariantB'

const COLUMNS: { stat: Stat; label: string; start?: boolean }[] = [
  { stat: 'active', label: 'Active', start: true },
  { stat: 'waiting_screening', label: 'Waiting', start: true },
  { stat: 'screened_out', label: 'Out' },
  { stat: 'screened_in', label: 'In' },
  { stat: 'waiting_evaluation', label: 'Waiting', start: true },
  { stat: 'acted_first', label: 'You first' },
  { stat: 'evaluation_failed', label: 'Failed' },
  { stat: 'evaluated', label: 'Done' },
  { stat: 'recommended', label: 'Apply or maybe' },
  { stat: 'closed', label: 'Closed', start: true },
]
/** What is left of the table beside a company. */
const COMPACT: Stat[] = ['active', 'screened_in', 'recommended']
const SIZES = [25, 50, 100]

export function VariantD() {
  return <VariantA beside />
}

export function VariantA({ beside = false }: { beside?: boolean }) {
  const q = useParam('q') ?? ''
  const group = useParam('group') as Group | null
  const sort = useParam('sort') ?? 'screened_in'
  const desc = useParam('desc') !== 'false'
  const size = Number(useParam('size') ?? 25)
  const at = Number(useParam('page') ?? 1)
  const page = usePage({ q, group, sort, desc, page: at, page_size: size })
  const [open, setOpen] = useState<number | null>(null)
  const chosen = Number(useParam('company'))
  const items = page.data?.items ?? []
  // The first company, unless the chosen one is on this page of the list
  const index = Math.max(0, items.findIndex((entry) => entry.id === chosen))
  const shown = beside ? items[index] : undefined
  const pick = (entry: Entry | undefined) => setParams({ company: entry ? String(entry.id) : null })
  const columns = beside ? COLUMNS.filter((c) => COMPACT.includes(c.stat)) : COLUMNS
  const groups = page.data?.groups ?? {}
  const all = GROUPS.reduce((sum, each) => sum + (groups[each.group]?.companies ?? 0), 0)

  function sortBy(next: string) {
    const nextDesc = next === sort ? !desc : next !== 'name'
    setParams({ sort: next, desc: String(nextDesc), page: null })
  }
  const header = (key: string, label: string, className?: string) => (
    <th
      key={key}
      className={className}
      aria-sort={sort === key ? (desc ? 'descending' : 'ascending') : undefined}
    >
      <button type="button" onClick={() => sortBy(key)}>
        {label}
        <span aria-hidden="true">{sort === key ? (desc ? '↓' : '↑') : ''}</span>
      </button>
    </th>
  )

  return (
    <section>
      <h2>Watchlist</h2>
      <div className="w-bar">
        <SearchBox />
        <WatchCompany />
      </div>
      <div className="segmented" role="group" aria-label="Show">
        <button type="button" aria-pressed={group === null} onClick={() => setParams({ group: null, page: null })}>
          All {count(all)}
        </button>
        {GROUPS.map((each) => (
          <button
            key={each.group}
            type="button"
            aria-pressed={group === each.group}
            onClick={() => setParams({ group: each.group, page: null })}
          >
            {each.label} {count(groups[each.group]?.companies ?? 0)}
          </button>
        ))}
      </div>
      {page.isPending && <Loading />}
      {page.isError && <p role="alert">Could not load the Watchlist.</p>}
      {page.data && page.data.total === 0 && <Nothing q={q} />}
      {page.data && page.data.total > 0 && (
        <div className={beside ? `d-split ${chosen ? 'd-chosen' : ''}` : undefined}>
          <div className="d-table">
          <div className={beside ? 'a-table d-pick' : 'a-table'} aria-busy={page.isPlaceholderData}>
            <table>
              <thead>
                {!beside && (
                  <tr className="a-over">
                    <td />
                    <td className="start" />
                    <th colSpan={3} className="start" scope="colgroup">Screening</th>
                    <th colSpan={5} className="start" scope="colgroup">Evaluation</th>
                    <td colSpan={3} className="start" />
                  </tr>
                )}
                <tr>
                  {header('name', 'Company')}
                  {columns.map((c) => header(c.stat, beside && c.stat === 'screened_in' ? 'Screened in' : c.label, c.start && !beside ? 'num start' : 'num'))}
                  {!beside && header('last_pull', 'Last pull')}
                  {!beside && (
                    <th>
                      <span className="visually-hidden">Details</span>
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {items.map((entry) =>
                  beside ? (
                    <PickRow
                      key={entry.id}
                      entry={entry}
                      columns={columns}
                      picked={entry.id === shown?.id}
                      pick={() => pick(entry)}
                    />
                  ) : (
                  <Row
                    key={entry.id}
                    entry={entry}
                    open={open === entry.id}
                    toggle={() => setOpen(open === entry.id ? null : entry.id)}
                  />
                  ),
                )}
              </tbody>
            </table>
          </div>
          <Pager at={page.data.page} size={size} total={page.data.total} />
          </div>
          {shown && (
            <aside key={shown.id} className="d-company" aria-label={shown.company_name}>
              <div className="d-nav">
                <button type="button" className="d-back" onClick={() => pick(undefined)}>
                  ← All companies
                </button>
                <button type="button" disabled={index === 0} onClick={() => pick(items[index - 1])}>
                  ↑ Previous company
                </button>
                <button type="button" disabled={index === items.length - 1} onClick={() => pick(items[index + 1])}>
                  ↓ Next company
                </button>
              </div>
              <Company entry={shown} onGone={() => pick(items[index + 1] ?? items[index - 1])} />
            </aside>
          )}
        </div>
      )}
      {!beside && <Definitions />}
    </section>
  )
}

function PickRow({ entry, columns, picked, pick }: { entry: Entry; columns: typeof COLUMNS; picked: boolean; pick: () => void }) {
  return (
    <tr className={picked ? 'picked' : undefined} onClick={pick}>
      <th scope="row">
        <button type="button" aria-current={picked || undefined}>
          {entry.company_name}
        </button>{' '}
        <StateBadges entry={entry} />
      </th>
      {entry.status === 'rejected_by_discovery' ? (
        <td colSpan={columns.length} className="a-reason">
          Rejected by discovery
        </td>
      ) : (
        columns.map((c) => <Num key={c.stat} entry={entry} {...c} start={false} />)
      )}
    </tr>
  )
}

function Num({ entry, stat, start }: { entry: Entry; stat: Stat; start?: boolean }) {
  const n = entry.stats[stat]
  return (
    <td
      className={`num ${start ? 'start' : ''} ${n === 0 ? 'zero' : ''} ${stat === 'screened_in' ? 'key' : ''} ${stat === 'evaluation_failed' && n > 0 ? 'bad' : ''}`}
    >
      {count(n)}
    </td>
  )
}

function Row({ entry, open, toggle }: { entry: Entry; open: boolean; toggle: () => void }) {
  const rejected = entry.status === 'rejected_by_discovery'
  return (
    <Fragment>
      <tr className={open ? 'open' : undefined}>
        <th scope="row">
          {entry.company_name} <small>{entry.ats_label}</small> <StateBadges entry={entry} />
        </th>
        {rejected ? (
          <td colSpan={COLUMNS.length} className="a-reason start">
            Rejected by discovery: {entry.board_decision?.reason}
          </td>
        ) : (
          COLUMNS.map((c) => <Num key={c.stat} entry={entry} {...c} />)
        )}
        <td className="a-pull">{entry.last_pull_at ? age(entry.last_pull_at) : 'never'}</td>
        <td>
          <button
            type="button"
            className="w-quiet"
            aria-expanded={open}
            aria-label={`${entry.company_name}: details and actions`}
            onClick={toggle}
          >
            {open ? '▴' : '▾'}
          </button>
        </td>
      </tr>
      {open && (
        <tr className="a-details">
          <td colSpan={COLUMNS.length + 3}>
            <About entry={entry} />
            <EntryActions entry={entry} />
          </td>
        </tr>
      )}
    </Fragment>
  )
}

function Pager({ at, size, total }: { at: number; size: number; total: number }) {
  const last = Math.max(1, Math.ceil(total / size))
  const go = (page: number) => {
    setParams({ page: String(page) })
    window.scrollTo(0, 0)
  }
  // The first, the last, and those around this one; a gap shows as an ellipsis
  const shown = [...new Set([1, at - 1, at, at + 1, last])].filter((p) => p >= 1 && p <= last).sort((a, b) => a - b)
  return (
    <nav className="a-pager" aria-label="Pages">
      <span>
        {count((at - 1) * size + 1)} to {count(Math.min(at * size, total))} of {companies(total)}
      </span>
      <label className="inline">
        Per page
        <select value={size} onChange={(event) => setParams({ size: event.target.value, page: null })}>
          {SIZES.map((each) => (
            <option key={each}>{each}</option>
          ))}
        </select>
      </label>
      <span className="w-inline">
        <button type="button" disabled={at === 1} onClick={() => go(at - 1)}>
          Previous
        </button>
        {shown.map((page, i) => (
          <Fragment key={page}>
            {i > 0 && page - shown[i - 1]! > 1 && <span className="hint">…</span>}
            <button type="button" aria-current={page === at ? 'page' : undefined} onClick={() => go(page)}>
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

function Nothing({ q }: { q: string }) {
  return <p>{q ? `No company here matches “${q}”.` : 'No companies here.'}</p>
}
