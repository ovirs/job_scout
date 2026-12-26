import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { getWatchlistCompanyOptions, getWatchlistCompanyQueryKey } from '../api/@tanstack/react-query.gen'
import type { WatchlistCompanyRead } from '../api/types.gen'
import { FRESH_COMPANY, refreshAfter, type View } from './view'

/** The one company open beside the list, of `listed`, the companies on the page; `current` says
 * that they are those the view asks for, rather than the last ones while those load.
 *
 * It stays open until the user picks another, or pages, sorts, searches or filters the list to
 * a page without it, which opens the first one there. The list changing by itself never closes
 * it: "Evaluate anyway" may well move its company to another page or filter, and its outcome
 * shows in the company. Once it leaves the list, removed say, the one after it opens. */
export function useOpenCompany(
  listed: WatchlistCompanyRead[],
  current: boolean,
  view: View,
  change: (changes: Partial<View>) => void,
) {
  const [openId, setOpenId] = useState(view.company)
  // Whether it is still to be looked for on the page the user asked for
  const [unsettled, setUnsettled] = useState(view.company === null)
  const [left, setLeft] = useState<{ id: number; index: number } | null>(null)

  const loaded = current && !listed.some((each) => each.id === left?.id)
  const settling = loaded && (unsettled || openId === null)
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
    enabled: loaded && id !== null && !row,
    retry: 1,
    refetchInterval: (query) => refreshAfter(query.state.data ? [query.state.data] : []),
  })
  const missing = loaded && id !== null && !row && alone.isError
  useEffect(() => {
    if (missing) setUnsettled(true)
  }, [missing])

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
      change(changes)
    },
    /** The open company is leaving the list. */
    leave() {
      if (id === null) return
      setLeft({ id, index })
      setUnsettled(true)
    },
  }
}
