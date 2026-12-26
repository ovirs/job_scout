import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { getWatchlistCompanyOptions, getWatchlistCompanyQueryKey } from '../api/@tanstack/react-query.gen'
import type { WatchlistCompanyRead } from '../api/types.gen'
import { refusal } from '../refusal'
import { FRESH_COMPANY, refreshAfter, type View } from './view'

/** The one company open beside the list, of `listed`, the companies on the page. `asked` says
 * that they are those the view asks for, rather than the last ones while those load; `fresh`,
 * that they were also just read, rather than kept from an earlier visit while read again. Only
 * then is it decided which company to open.
 *
 * It stays open until the user picks another, or pages, sorts, searches or filters the list to
 * a page without it, which opens the first one there. The list changing by itself never closes
 * it: "Evaluate anyway" may well move its company to another page or filter, and its outcome
 * shows in the company. Once it leaves the list, removed say, the one after it opens. */
export function useOpenCompany(
  listed: WatchlistCompanyRead[],
  asked: boolean,
  fresh: boolean,
  view: View,
  change: (changes: Partial<View>) => void,
) {
  const [openId, setOpenId] = useState(view.company)
  // Whether it is still to be looked for on the page the user asked for
  const [unsettled, setUnsettled] = useState(view.company === null)
  const [left, setLeft] = useState<{ id: number; index: number } | null>(null)

  const settling =
    fresh && !listed.some((each) => each.id === left?.id) && (unsettled || openId === null)
  let id = openId
  if (settling) {
    const next = left
      ? listed[Math.min(Math.max(left.index, 0), listed.length - 1)]
      : (listed.find((each) => each.id === openId) ?? listed[0])
    id = next?.id ?? null
  }
  useEffect(() => {
    if (!settling) return
    setOpenId(id)
    setUnsettled(false)
    setLeft(null)
    if (view.company !== null && view.company !== id) change({ company: id, ...FRESH_COMPANY })
  })

  const index = listed.findIndex((each) => each.id === id)
  const row = listed[index]
  // Off the page, it is read by itself, starting from what the page last said of it
  const path = { entry_id: id ?? 0 }
  const queryClient = useQueryClient()
  useEffect(() => {
    if (row) {
      queryClient.setQueryData(getWatchlistCompanyQueryKey({ path: { entry_id: row.id } }), row)
    }
  }, [queryClient, row])
  const alone = useQuery({
    ...getWatchlistCompanyOptions({ path }),
    enabled: asked && id !== null && !row,
    retry: 1,
    refetchInterval: (query) => refreshAfter(query.state.data ? [query.state.data] : []),
  })
  // The app says there is no such company; it may also just not have answered
  const missing = asked && id !== null && !row && refusal(alone.error) !== null
  useEffect(() => {
    if (missing) setUnsettled(true)
  }, [missing])

  // What is open by the time a request for a company ends, which may be another one
  const openNow = useRef({ id, index })
  useLayoutEffect(() => {
    openNow.current = { id, index }
  })

  return {
    company: row ?? (id === null ? undefined : alone.data),
    /** Its place on the page; -1 when it is not on it. */
    index,
    /** Open this company. */
    open(next: number) {
      setOpenId(next)
      setUnsettled(false)
      setLeft(null)
      change({ company: next, ...FRESH_COMPANY })
    },
    /** Ask for another page of the list, or for another list. */
    move(changes: Partial<View>) {
      setUnsettled(true)
      setLeft(null)
      change(changes)
    },
    /** This company is leaving the list: the next one opens, if it is still the open one. */
    leave(leaving: number) {
      if (openNow.current.id !== leaving) return
      setLeft({ id: leaving, index: openNow.current.index })
      setUnsettled(true)
    },
  }
}
