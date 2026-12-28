import { useMutation, useQuery } from '@tanstack/react-query'
import { type MouseEvent, type RefObject, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import { evaluateAnywayMutation, listCompanyPostingsQueryKey } from '../api/@tanstack/react-query.gen'
import { listCompanyPostings } from '../api/sdk.gen'
import type { CompanyPostingRead, CompanyStats, WatchlistCompanyRead } from '../api/types.gen'
import { Badge, type Tone } from '../Badge'
import { RecommendationBadge, UNDER_WAY_LABELS } from '../EvaluationBadges'
import { refusal } from '../refusal'
import { ScreeningScoreBadge } from '../ScreeningScoreBadge'
import { Loading } from '../Waiting'
import { SearchInput } from './SearchInput'
import { useRefresh } from './useRefresh'
import { count, FRESH_COMPANY, type PostingTab, refreshAfter, type Scroll, TABS, type View } from './view'

const PAGE_SIZE = 50

/** Every posting pulled for the company, a tab at a time, loading more as the list scrolls. */
export function CompanyPostings({
  company,
  tab,
  find,
  explained,
  returnTo,
  onChange,
}: {
  company: WatchlistCompanyRead
  tab: PostingTab
  find: string
  explained: boolean // "What the numbers mean" is open
  returnTo: RefObject<Scroll | null>
  onChange: (changes: Partial<View>, leftAt?: Scroll) => void
}) {
  const { label, empty } = TABS.find((each) => each.tab === tab)!
  const [sent, setSent] = useState<string | null>(null)
  // How many to show, by PAGE_SIZE: as many as there were, back from a posting
  const [wanted, setWanted] = useState(() =>
    returnTo.current?.company === company.id ? returnTo.current.wanted : PAGE_SIZE,
  )

  // All that is shown is read at once, and more by reading it all again with more, rather than
  // page after page: postings move at any time, and one could be on two pages, or on none.
  // The key leaves out how many, so that the list stays while more of it loads.
  const path = { entry_id: company.id }
  const postings = useQuery({
    queryKey: listCompanyPostingsQueryKey({ path, query: { tab, q: find } }),
    queryFn: async ({ signal }) => {
      const query = { tab, q: find, page_size: wanted }
      return (await listCompanyPostings({ path, query, signal, throwOnError: true })).data
    },
    // The list stays while the next search loads, but not while another tab does
    placeholderData: (last, before) =>
      before?.queryKey[0].query?.tab === tab ? last : undefined,
    refetchInterval: (query) => refreshAfter(query.state.data ? [query.state.data] : []),
  })
  const { data, isError, isFetching, isPlaceholderData, refetch } = postings
  const loaded = data !== undefined && !isPlaceholderData
  const items = data?.items ?? []
  const total = data?.total ?? 0
  const complete = loaded && data.page_size >= wanted // but for what there is beyond `wanted`

  const short = loaded && !complete && !isFetching && !isError
  useEffect(() => {
    if (short) void refetch()
  }, [short, refetch])

  // The company's numbers come with the postings too, and the last two tabs only show while they
  // hold any. When the company's own say otherwise, one of them was read before a change.
  const stats = loaded ? data.stats : company.stats
  const tabs = TABS.filter(
    (each) => each.tab.startsWith('screened') || stats[each.tab] > 0 || each.tab === tab,
  )
  const counts = find ? data?.counts : stats
  const emptied = !tab.startsWith('screened') && loaded && !isFetching && stats[tab] === 0
  const leaveEmptied = useEffectEvent(() => show({ tab: FRESH_COMPANY.tab }))
  useEffect(() => {
    if (emptied) leaveEmptied()
  }, [emptied])
  const apart = !same(stats, company.stats)
  const refresh = useRefresh()
  const catchUp = useEffectEvent(() => void refresh({ cancelRefetch: false }))
  useEffect(() => {
    if (!apart) return
    const timer = setInterval(() => catchUp(), 1000)
    return () => clearInterval(timer)
  }, [apart])

  const top = useRef<HTMLDivElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const hasMore = loaded && total > data.page_size
  useEffect(() => {
    // After a failure, only the user asks for more
    if (!end.current || !hasMore || !complete || isError) return
    const seen = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setWanted(wanted + PAGE_SIZE)
      },
      { root: paneOf(end.current), rootMargin: '600px' },
    )
    seen.observe(end.current)
    return () => seen.disconnect()
  }, [hasMore, complete, isError, wanted])

  // Back from a posting, to where the list was left
  useLayoutEffect(() => {
    const target = returnTo.current
    if (target?.company !== company.id || !complete || !top.current) return
    returnTo.current = null
    const pane = paneOf(top.current)
    const posting = top.current.querySelector(`[data-posting="${target.posting}"]`)
    if (pane) window.scrollTo(0, target.page)
    const scrolls = pane ?? document.documentElement
    // By the posting itself, or as far down as it was when the posting is no longer there
    if (posting) scrolls.scrollBy(0, below(pane, posting) - target.offset)
    else scrolls.scrollTo(0, pane ? target.pane : target.page)
  }, [returnTo, company.id, complete])

  /** Show another list, from its top. */
  function show(changes: Partial<View>) {
    setWanted(PAGE_SIZE)
    onChange(changes)
    toTop()
  }

  /** From far down one list, start at the top of the next. */
  function toTop() {
    if (!top.current) return
    const pane = paneOf(top.current)
    const past = below(pane, top.current)
    if (past < 0) (pane ?? window).scrollBy(0, past)
  }

  /** Keep where the list is as the user leaves it for a posting, to come back to. */
  function leaving(event: MouseEvent) {
    const posting = (event.target as Element).closest('a')?.closest('li')
    if (!posting) return
    const pane = paneOf(posting)
    onChange(
      { tab, find },
      {
        company: company.id,
        posting: Number(posting.dataset.posting),
        offset: below(pane, posting),
        pane: pane?.scrollTop ?? 0,
        page: window.scrollY,
        // More may show than is wanted, kept from an earlier visit to the tab
        wanted: Math.max(wanted, data?.page_size ?? 0),
        explained,
      },
    )
  }

  return (
    <div ref={top}>
      <div className="posting-tabs">
        <div className="segmented" role="group" aria-label="Postings">
          {tabs.map((each) => (
            <button
              key={each.tab}
              type="button"
              aria-pressed={each.tab === tab}
              onClick={() => {
                if (each.tab === tab) return toTop()
                show({ tab: each.tab })
                setSent(null)
              }}
            >
              {each.label} {counts ? count(counts[each.tab]) : '…'}
            </button>
          ))}
        </div>
        <div className="posting-search">
          <SearchInput
            label="Search this company’s postings"
            placeholder="Search posting titles"
            q={find}
            onSearch={(next) => show({ find: next })}
          />
          <span className="hint" role="status">
            {sent
              ? `“${sent}” is under Screened in now.`
              : tab === 'screened_out' && total > 0 && 'Near misses first'}
          </span>
        </div>
      </div>
      {postings.isPending && <Loading />}
      {isError && !data && <p role="alert">Could not load the postings.</p>}
      {loaded && total === 0 && <p>{find ? `No title here contains “${find}”.` : empty}</p>}
      {items.length > 0 && (
        <ul
          className="rows company-postings"
          aria-label={label}
          aria-busy={isPlaceholderData}
          onClick={leaving}
        >
          {items.map((posting) => (
            <PostingRow key={posting.id} posting={posting} onSent={() => setSent(posting.title)} />
          ))}
        </ul>
      )}
      {hasMore && !isError && (
        <div ref={end}>
          <Loading label="Loading more" />
        </div>
      )}
      {isError && data && (
        <div className="actions">
          <p role="alert">
            Could not load {complete ? 'the latest postings' : 'more postings'}.
          </p>
          <button type="button" onClick={() => void refetch()}>
            Try again
          </button>
        </div>
      )}
    </div>
  )
}

/** What the company scrolls in: its own pane where there is room for one, or null for the page. */
function paneOf(element: Element): Element | null {
  const pane = element.closest('.watchlist-company')
  return pane && getComputedStyle(pane).overflowY === 'auto' ? pane : null
}

function same(one: CompanyStats, other: CompanyStats): boolean {
  return (Object.keys(one) as (keyof CompanyStats)[]).every((name) => one[name] === other[name])
}

/** How far down the element is from the top of the pane, or of the window. */
function below(pane: Element | null, element: Element): number {
  return element.getBoundingClientRect().top - (pane?.getBoundingClientRect().top ?? 0)
}

/** Where the Evaluation of a posting without one stands; the other standings say nothing more
 * than the tab does. */
const STANDINGS: Partial<
  Record<CompanyPostingRead['standing'], { label: string; tone?: Tone; busy?: boolean }>
> = {
  evaluation_queued: { label: UNDER_WAY_LABELS.queued, tone: 'accent', busy: true },
  evaluation_running: { label: UNDER_WAY_LABELS.running, tone: 'accent', busy: true },
  evaluation_waiting: { label: UNDER_WAY_LABELS.waiting },
  evaluation_due: { label: 'Waiting for Evaluation' },
  triaged_first: { label: 'Triaged before Evaluation' },
  application_first: { label: 'Application before Evaluation' },
  evaluation_failed: { label: 'Evaluation failed', tone: 'bad' },
}

function PostingRow({ posting, onSent }: { posting: CompanyPostingRead; onSent: () => void }) {
  const standing = STANDINGS[posting.standing]
  return (
    <li data-posting={posting.id}>
      <a href={`#/job-postings/${posting.id}`}>{posting.title}</a>
      <span className="hint">{posting.location_text}</span>
      <span className="posting-badges">
        {posting.closed_at && <Badge>Closed on {posting.closed_at.slice(0, 10)}</Badge>}
        {posting.recommendation && <RecommendationBadge recommendation={posting.recommendation} />}
        {standing && (
          <Badge tone={standing.tone} busy={standing.busy}>
            {standing.label}
          </Badge>
        )}
        {posting.screening_failed.map((failed) => (
          <ScreeningScoreBadge key={failed.question} {...failed} needs={failed.threshold} />
        ))}
        {posting.standing === 'screened_out' && <EvaluateAnyway posting={posting} onSent={onSent} />}
      </span>
    </li>
  )
}

function EvaluateAnyway({ posting, onSent }: { posting: CompanyPostingRead; onSent: () => void }) {
  const refresh = useRefresh()
  const evaluate = useMutation({
    ...evaluateAnywayMutation(),
    onSuccess: () => {
      onSent()
      return refresh()
    },
  })
  return (
    <>
      <button
        type="button"
        aria-label={`Evaluate anyway: ${posting.title}`}
        disabled={evaluate.isPending}
        aria-busy={evaluate.isPending}
        onClick={() => evaluate.mutate({ path: { job_posting_id: posting.id } })}
      >
        {evaluate.isPending ? 'Queuing…' : 'Evaluate anyway'}
      </button>
      {evaluate.isError && (
        <span role="alert">
          {refusal(evaluate.error) ?? 'Could not queue the Evaluation. Try again.'}
        </span>
      )}
    </>
  )
}
