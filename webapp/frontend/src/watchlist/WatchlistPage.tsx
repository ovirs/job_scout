import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useLayoutEffect, useRef, useState } from 'react'
import { listWatchlistOptions } from '../api/@tanstack/react-query.gen'
import { Loading } from '../Waiting'
import { CompanyTable, Pager } from './CompanyTable'
import { CompanyView } from './CompanyView'
import { SearchInput } from './SearchInput'
import { useOpenCompany } from './useOpenCompany'
import { count, FILTERS, FRESH_COMPANY, leftAt, refreshAfter, useArrivals, useView, type View } from './view'
import { WatchCompany } from './WatchCompany'

/** The companies whose boards the Pipelines pull: a table of them, a page at a time, with one
 * always open beside it. */
export function WatchlistPage() {
  return <Watchlist key={useArrivals()} />
}

function Watchlist() {
  const [view, change] = useView()
  const { q, filter, sort, order, page, size } = view
  const list = useQuery({
    ...listWatchlistOptions({ query: { q, filter, sort, order, page, page_size: size } }),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => refreshAfter(query.state.data?.items ?? []),
  })
  const items = list.data?.items ?? []
  const asked = list.isSuccess && !list.isPlaceholderData
  const opened = useOpenCompany(items, asked, asked && !list.isFetching, view, change)
  const { company, index } = opened
  // Taken up by the company's postings, once those there were are loaded again
  const returnTo = useRef(useState(leftAt)[0])
  const { table, leaving } = usePhoneScroll(view.company)

  function open(id: number) {
    returnTo.current = null
    opened.open(id)
  }
  const reload = (changes: Partial<View>) => opened.move({ page: 1, ...changes })
  const counts = list.data?.counts
  return (
    // On a phone, a picked company shows in place of the list and all that is about it
    <section className={view.company === null ? undefined : 'company-picked'}>
      <h2>Watchlist</h2>
      <div className="watchlist-bar">
        <SearchInput
          label="Search companies"
          placeholder="Search by company or board name"
          q={q}
          onSearch={(next) => reload({ q: next })}
        />
        <WatchCompany
          onShow={(added) => {
            open(added.id)
            change({ q: added.company_name, filter: null, page: 1 })
          }}
        />
      </div>
      <div className="segmented" role="group" aria-label="Show">
        <button type="button" aria-pressed={filter === null} onClick={() => reload({ filter: null })}>
          All {counts && count(counts.all)}
        </button>
        {FILTERS.map((each) => (
          <button
            key={each.filter}
            type="button"
            aria-pressed={filter === each.filter}
            onClick={() => reload({ filter: each.filter })}
          >
            {each.label} {counts && count(counts[each.filter])}
          </button>
        ))}
      </div>
      {list.isPending && <Loading />}
      {list.isError && <p role="alert">Could not load the Watchlist.</p>}
      {list.data && items.length === 0 && <p>{nothing(view, list.data.counts.all)}</p>}
      {(items.length > 0 || company) && (
        <div className="watchlist">
          <div className="watchlist-table" ref={table}>
            {list.data && items.length > 0 && (
              <>
                <CompanyTable
                  items={items}
                  openId={company?.id}
                  view={view}
                  busy={list.isPlaceholderData}
                  onOpen={(id) => {
                    leaving()
                    open(id)
                  }}
                  onSort={reload}
                />
                <Pager
                  at={list.data.page}
                  size={list.data.page_size}
                  total={list.data.total}
                  onMove={opened.move}
                />
              </>
            )}
          </div>
          <aside
            key={company?.id}
            className="watchlist-company"
            aria-label={company?.company_name ?? 'Company'}
          >
            <div className="company-nav">
              <button
                type="button"
                className="back"
                onClick={() => change({ company: null, ...FRESH_COMPANY })}
              >
                ← All companies
              </button>
              <button
                type="button"
                aria-label="Previous company"
                disabled={index <= 0}
                onClick={() => open(items[index - 1]!.id)}
              >
                ↑ Previous
              </button>
              <button
                type="button"
                aria-label="Next company"
                disabled={index < 0 || index >= items.length - 1}
                onClick={() => open(items[index + 1]!.id)}
              >
                ↓ Next
              </button>
            </div>
            {company ? (
              <CompanyView
                company={company}
                // The address's tab and search are those of the company picked
                tab={view.company === company.id ? view.tab : FRESH_COMPANY.tab}
                find={view.company === company.id ? view.find : FRESH_COMPANY.find}
                returnTo={returnTo}
                onChange={(changes, scroll) => change({ company: company.id, ...changes }, scroll)}
                onLeave={opened.leave}
                leavesOnceAdded={filter === 'rejected'}
              />
            ) : (
              <Loading />
            )}
          </aside>
        </div>
      )}
    </section>
  )
}

function nothing({ q, filter }: View, found: number): string {
  if (q) return found === 0 ? `No company matches “${q}”.` : `No company here matches “${q}”.`
  return filter === null || found === 0 ? 'No companies watched yet.' : 'No companies here.'
}

/** Where only the list or the company shows, a picked company starts at its top, and going back
 * to the list finds it where it was. `leaving` is to be called as a company is picked in it. */
function usePhoneScroll(picked: number | null) {
  const table = useRef<HTMLDivElement>(null)
  const last = useRef(picked)
  const listAt = useRef(0)
  useLayoutEffect(() => {
    const before = last.current
    last.current = picked
    if (before === picked || !table.current) return
    const shows = table.current.offsetParent !== null
    if (picked === null) {
      window.scrollTo(0, listAt.current)
    } else if (!shows) {
      const top = table.current.parentElement!.getBoundingClientRect().top
      if (top < 0) window.scrollBy(0, top)
    }
    if (shows) listAt.current = 0
  }, [picked])
  return { table, leaving: () => (listAt.current = window.scrollY) }
}
