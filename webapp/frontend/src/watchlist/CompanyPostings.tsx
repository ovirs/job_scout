import { useInfiniteQuery, useMutation } from '@tanstack/react-query'
import { type MouseEvent, type RefObject, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import {
  evaluateAnywayMutation,
  listCompanyPostingsInfiniteQueryKey,
} from '../api/@tanstack/react-query.gen'
import { listCompanyPostings } from '../api/sdk.gen'
import type { CompanyPostingRead, WatchlistCompanyRead } from '../api/types.gen'
import { Badge, type Tone } from '../Badge'
import { RecommendationBadge, UNDER_WAY_LABELS } from '../EvaluationPanel'
import { refusal } from '../refusal'
import { ScreeningScoreBadge } from '../ScreeningScoreBadge'
import { Loading } from '../Waiting'
import { SearchInput } from './SearchInput'
import { useRefresh } from './useRefresh'
import { count, type PostingTab, refreshAfter, type Scroll, TABS, type View } from './view'

const PAGE_SIZE = 50

/** Every posting pulled for the company, a tab at a time, loading more as the list scrolls. */
export function CompanyPostings({
  company,
  tab: asked,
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
  const { stats } = company
  // The last two tabs only show while they hold any
  const tabs = TABS.filter((each) => each.tab.startsWith('screened') || stats[each.tab] > 0)
  const { tab, empty } = tabs.find((each) => each.tab === asked) ?? TABS[0]!
  const [sent, setSent] = useState<string | null>(null)

  const path = { entry_id: company.id }
  const query = { tab, q: find, page_size: PAGE_SIZE }
  const postings = useInfiniteQuery({
    queryKey: listCompanyPostingsInfiniteQueryKey({ path, query }),
    queryFn: async ({ pageParam: page, signal }) => {
      const options = { path, query: { ...query, page }, signal, throwOnError: true } as const
      return (await listCompanyPostings(options)).data
    },
    initialPageParam: 1,
    getNextPageParam: (last) => (last.page * last.page_size < last.total ? last.page + 1 : null),
    // The list stays while the next search loads, but not while another tab does
    placeholderData: (last, before) =>
      before?.queryKey[0].query?.tab === tab ? last : undefined,
    refetchInterval: (query) => refreshAfter(query.state.data?.pages.slice(0, 1) ?? []),
  })
  const loaded = postings.isSuccess && !postings.isPlaceholderData
  const pages = postings.data?.pages ?? []
  const total = pages[0]?.total ?? 0
  // A posting may move to a later page between the two being read
  const items = [
    ...new Map(pages.flatMap((page) => page.items).map((each) => [each.id, each])).values(),
  ]
  // While searching, each tab says how many match there
  const counts = find ? pages[0]?.counts : stats

  const top = useRef<HTMLDivElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const { refetch, isFetching, isFetchNextPageError, isPlaceholderData } = postings
  // After a page that failed to load, only the user asks for it again
  const hasNextPage = postings.hasNextPage && !isFetchNextPageError
  // Never in place of a refresh under way, whose earlier pages the next one is to follow
  const fetchNextPage = useEffectEvent(() => void postings.fetchNextPage({ cancelRefetch: false }))
  // Postings moved between two pages being read, so one may be missing from both: read them again
  const moved = loaded && pages.some((page) => page.total !== total)
  useEffect(() => {
    if (moved && !isFetching) void refetch()
  }, [moved, isFetching, refetch])
  useEffect(() => {
    if (!end.current || !hasNextPage || isFetching) return
    const seen = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) fetchNextPage()
      },
      { root: paneOf(end.current), rootMargin: '600px' },
    )
    seen.observe(end.current)
    return () => seen.disconnect()
  }, [hasNextPage, isFetching, items.length])

  // Back from a posting, to where the list was left, loading as much of it as there was
  useLayoutEffect(() => {
    const target = returnTo.current
    if (target?.company !== company.id || !loaded || !top.current) return
    const pane = paneOf(top.current)
    const scrolls = pane ?? document.documentElement
    const posting = top.current.querySelector(`[data-posting="${target.posting}"]`)
    // By the posting itself, or as far down as it was when the posting is no longer there
    const to = posting
      ? scrolls.scrollTop + below(pane, posting) - target.offset
      : pane
        ? target.pane
        : target.page
    if (hasNextPage && scrolls.scrollHeight - scrolls.clientHeight < to) {
      if (!isFetching) fetchNextPage()
      return
    }
    returnTo.current = null
    if (pane) window.scrollTo(0, target.page)
    scrolls.scrollTo(0, to)
  }, [returnTo, company.id, loaded, hasNextPage, isFetching, items.length])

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
                onChange({ tab: each.tab })
                setSent(null)
                toTop()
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
            onSearch={(next) => {
              onChange({ find: next })
              toTop()
            }}
          />
          <span className="hint" role="status">
            {sent
              ? `“${sent}” is under Screened in now.`
              : tab === 'screened_out' && total > 0 && 'Near misses first'}
          </span>
        </div>
      </div>
      {postings.isPending && <Loading />}
      {postings.isError && !isFetchNextPageError && (
        <p role="alert">Could not load the postings.</p>
      )}
      {loaded && total === 0 && <p>{find ? `No title here contains “${find}”.` : empty}</p>}
      {items.length > 0 && (
        <ul
          className="rows company-postings"
          aria-label={TABS.find((each) => each.tab === tab)!.label}
          aria-busy={isPlaceholderData}
          onClick={leaving}
        >
          {items.map((posting) => (
            <PostingRow key={posting.id} posting={posting} onSent={() => setSent(posting.title)} />
          ))}
        </ul>
      )}
      {hasNextPage && (
        <div ref={end}>
          <Loading label="Loading more" />
        </div>
      )}
      {isFetchNextPageError && (
        <div className="actions">
          <p role="alert">Could not load more postings.</p>
          <button type="button" onClick={() => void postings.fetchNextPage({ cancelRefetch: false })}>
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
