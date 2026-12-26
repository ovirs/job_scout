// PROTOTYPE (#256), throwaway. B: a narrow list beside one company. The list loads more as it
// scrolls; the company shows its numbers as steps, and the postings behind them. Built for
// reading one company at a time.
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { RecommendationBadge } from '../EvaluationPanel'
import { Badge } from '../Badge'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { About, companies, count, Definitions, EntryActions, SearchBox, StateBadges, WatchCompany } from './controls'
import { type Entry, get, type Group, GROUPS, type Page, type Posting, setParams, type Show, useEvaluateAnyway, useParam, usePostings } from './store'

const SIZE = 40
const SORTS = [
  { sort: 'recommended', label: 'Most apply or maybe' },
  { sort: 'screened_in', label: 'Most screened in' },
  { sort: 'active', label: 'Most active' },
  { sort: 'added', label: 'Newest on the list' },
  { sort: 'name', label: 'Name' },
]

export function VariantB() {
  const q = useParam('q') ?? ''
  const group = useParam('group') as Group | null
  const asked = useParam('sort')
  const sort = SORTS.some((s) => s.sort === asked) ? asked! : 'recommended'
  const rare = useParam('data') === 'rare'
  const chosen = Number(useParam('company'))
  const params = { q, group, sort, desc: sort !== 'name', page_size: SIZE, rare }
  const list = useInfiniteQuery({
    queryKey: ['prototype-watchlist', 'list', params],
    queryFn: ({ pageParam }) => get<Page>('', { ...params, page: pageParam }),
    initialPageParam: 1,
    getNextPageParam: (page) => (page.page * page.page_size < page.total ? page.page + 1 : null),
    placeholderData: keepPreviousData,
  })
  const items = list.data?.pages.flatMap((page) => page.items) ?? []
  const total = list.data?.pages[0]?.total ?? 0
  const shown = items.find((entry) => entry.id === chosen) ?? items[0]

  // Loads the next page as the end of the list comes near
  const pane = useRef<HTMLDivElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const { fetchNextPage, hasNextPage, isFetchingNextPage } = list
  useEffect(() => {
    if (!end.current || !hasNextPage || isFetchingNextPage) return
    const seen = new IntersectionObserver((found) => found[0]?.isIntersecting && void fetchNextPage(), {
      root: pane.current,
      rootMargin: '300px',
    })
    seen.observe(end.current)
    return () => seen.disconnect()
  }, [fetchNextPage, hasNextPage, isFetchingNextPage, items.length])

  return (
    <section>
      <div className="w-bar">
        <h2>Watchlist</h2>
        <WatchCompany />
      </div>
      <div className="b-layout">
        <div className="b-side">
          <div className="b-filters">
            <SearchBox />
            <select
              aria-label="Show"
              value={group ?? ''}
              onChange={(event) => setParams({ group: event.target.value || null })}
            >
              <option value="">All companies</option>
              {GROUPS.map((each) => (
                <option key={each.group} value={each.group}>
                  {each.label}
                </option>
              ))}
            </select>
            <select aria-label="Sort by" value={sort} onChange={(event) => setParams({ sort: event.target.value })}>
              {SORTS.map((each) => (
                <option key={each.sort} value={each.sort}>
                  {each.label}
                </option>
              ))}
            </select>
          </div>
          <p className="b-count hint">
            {count(items.length)} of {companies(total)} loaded, {SIZE} at a time
          </p>
          <div className="b-list" ref={pane}>
            {list.isPending && <Loading />}
            {list.isError && <p role="alert">Could not load the Watchlist.</p>}
            {items.map((entry) => (
              <button
                key={entry.id}
                type="button"
                aria-pressed={entry.id === shown?.id}
                onClick={() => setParams({ company: String(entry.id) })}
              >
                <strong>{entry.company_name}</strong>
                <Line entry={entry} />
              </button>
            ))}
            {hasNextPage && (
              <div ref={end}>
                <Loading label="Loading more" />
              </div>
            )}
          </div>
        </div>
        {shown ? (
          <Company key={shown.id} entry={shown} onGone={() => setParams({ company: null })} />
        ) : (
          list.isSuccess && <p>{q ? `No company matches “${q}”.` : 'No companies here.'}</p>
        )}
      </div>
    </section>
  )
}

function Line({ entry }: { entry: Entry }) {
  const { active, screened_in, recommended } = entry.stats
  if (entry.group === 'rejected') return <small>Rejected by discovery</small>
  if (entry.group === 'attention') return <small className="bad">{entry.status === 'broken' ? 'Broken' : entry.last_pull_status === 'failed' ? 'Last pull failed' : 'Board not checked yet'}</small>
  if (active === 0) return <small>Nothing active</small>
  return (
    <small>
      {count(active)} active, {count(screened_in)} in
      {recommended > 0 && <b> · {count(recommended)} apply or maybe</b>}
    </small>
  )
}

export function Company({ entry, onGone }: { entry: Entry; onGone: () => void }) {
  const { stats } = entry
  return (
    <article className="b-company">
      <header>
        <h3>{entry.company_name}</h3>
        <span className="badges">
          <Badge>{entry.ats_label}</Badge>
          {entry.status === 'rejected_by_discovery' && <Badge tone="warn">Rejected by discovery</Badge>}
          <StateBadges entry={entry} />
        </span>
      </header>
      <About entry={entry} />
      <EntryActions entry={entry} onGone={onGone} />
      {entry.status !== 'rejected_by_discovery' && (
        <>
          <ol className="b-steps">
            <Step n={stats.active} label="active" notes={[stats.closed > 0 && `${count(stats.closed)} closed, not counted`]} />
            <Step
              n={stats.screened_in}
              label="screened in"
              notes={[
                stats.screened_out > 0 && `${count(stats.screened_out)} screened out`,
                stats.waiting_screening > 0 && `${count(stats.waiting_screening)} waiting for Screening`,
              ]}
            />
            <Step
              n={stats.evaluated}
              label="evaluated"
              notes={[
                stats.waiting_evaluation > 0 && `${count(stats.waiting_evaluation)} waiting for Evaluation`,
                stats.acted_first > 0 && `${count(stats.acted_first)} you acted on first`,
                stats.evaluation_failed > 0 && `${count(stats.evaluation_failed)} failed`,
              ]}
            />
            <Step
              n={stats.recommended}
              label="apply or maybe"
              notes={[stats.evaluated > stats.recommended && `${count(stats.evaluated - stats.recommended)} to skip`]}
            />
          </ol>
          <Definitions />
          {stats.active + stats.closed > 0 && <Postings entry={entry} />}
        </>
      )}
    </article>
  )
}

function Step({ n, label, notes }: { n: number; label: string; notes: (string | false)[] }) {
  return (
    <li>
      <span className={n === 0 ? 'zero' : undefined}>{count(n)}</span> {label}
      {notes.map((note) => note && <small key={note}>{note}</small>)}
    </li>
  )
}

const SHOWS: { show: Show; label: string; empty: string }[] = [
  { show: 'screened_in', label: 'Screened in', empty: 'None of its postings screened in.' },
  { show: 'screened_out', label: 'Screened out', empty: 'None of its postings screened out.' },
  { show: 'waiting_screening', label: 'Waiting for Screening', empty: 'None waiting.' },
  { show: 'closed', label: 'Closed', empty: 'None closed.' },
]

/** What the company scrolls in: its own pane where there is room for one, or null for the page. */
function paneOf(element: Element): Element | null {
  const pane = element.closest('.d-company')
  return pane && getComputedStyle(pane).overflowY === 'auto' ? pane : null
}

/** Every posting pulled for the company, a part at a time, loading more as the list scrolls. */
function Postings({ entry }: { entry: Entry }) {
  // The address names the company too, so that the next company starts on its screened in
  const [of, asked] = (useParam('show') ?? '').split('.')
  const { show, empty } = SHOWS.find((each) => of === String(entry.id) && each.show === asked) ?? SHOWS[0]!
  const find = useParam('find') ?? ''
  const q = find.startsWith(`${entry.id}.`) ? find.slice(`${entry.id}.`.length) : ''
  const [sent, setSent] = useState<string | null>(null)
  const postings = usePostings(entry.id, show, q)
  // While searching, each tab says how many match there
  const counts = q ? postings.data?.pages[0]?.counts : entry.stats
  const items = postings.data?.pages.flatMap((page) => page.items) ?? []
  const total = postings.data?.pages[0]?.total ?? 0

  const top = useRef<HTMLDivElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const { fetchNextPage, hasNextPage, isFetchingNextPage } = postings
  useEffect(() => {
    if (!end.current || !hasNextPage || isFetchingNextPage) return
    const seen = new IntersectionObserver((found) => found[0]?.isIntersecting && void fetchNextPage(), {
      root: paneOf(end.current),
      rootMargin: '600px',
    })
    seen.observe(end.current)
    return () => seen.disconnect()
  }, [fetchNextPage, hasNextPage, isFetchingNextPage, items.length])

  const pick = (next: Show) => {
    setParams({ show: next === 'screened_in' ? null : `${entry.id}.${next}` })
    setSent(null)
    toTop()
  }
  // From far down one list, start at the top of the next
  const toTop = () => {
    if (!top.current) return
    const pane = paneOf(top.current)
    const past = (pane?.getBoundingClientRect().top ?? 0) - top.current.getBoundingClientRect().top
    if (past > 0) (pane ?? window).scrollBy(0, -past)
  }
  return (
    <div ref={top}>
      <div className="p-tabs">
        <div className="segmented" role="group" aria-label="Postings">
          {SHOWS.filter((each) => each.show.startsWith('screened') || entry.stats[each.show] > 0).map((each) => (
            <button key={each.show} type="button" aria-pressed={each.show === show} onClick={() => pick(each.show)}>
              {each.label} {counts ? count(counts[each.show]) : '…'}
            </button>
          ))}
        </div>
        <div className="p-find">
          <PostingSearch
            q={q}
            search={(typed) => {
              setParams({ find: typed === '' ? null : `${entry.id}.${typed}` })
              toTop()
            }}
          />
          <span className="hint" role="status">
            {sent ? `“${sent}” is under Screened in now.` : show === 'screened_out' && total > 0 && 'Near misses first'}
          </span>
        </div>
      </div>
      {postings.isPending && <Loading />}
      {postings.isError && <p role="alert">Could not load the postings.</p>}
      {postings.isSuccess && total === 0 && <p>{q ? `No title here contains “${q}”.` : empty}</p>}
      {items.length > 0 && (
        <ul className="rows b-postings" aria-busy={postings.isPlaceholderData}>
          {items.map((posting) => (
            <PostingRow key={posting.id} posting={posting} show={show} onSent={() => setSent(posting.title)} />
          ))}
        </ul>
      )}
      {hasNextPage && (
        <div ref={end} className="hint">
          <Loading label={`${count(items.length)} of ${count(total)}, loading more`} />
        </div>
      )}
    </div>
  )
}

function PostingSearch({ q, search }: { q: string; search: (typed: string) => void }) {
  const [typed, setTyped] = useState(q)
  useEffect(() => {
    if (typed.trim() === q) return
    const timer = setTimeout(() => search(typed.trim()), 250)
    return () => clearTimeout(timer)
  })
  return (
    <input
      type="search"
      aria-label="Search this company’s postings"
      placeholder="Search posting titles"
      value={typed}
      onChange={(event) => setTyped(event.target.value)}
    />
  )
}

const QUESTIONS = { title: 'Title', location: 'Location', focus: 'Focus' }

function PostingRow({ posting, show, onSent }: { posting: Posting; show: Show; onSent: () => void }) {
  const evaluate = useEvaluateAnyway(onSent)
  return (
    <li>
      <a href={`#/job-postings/${posting.id}`}>{posting.title}</a>
      <span className="hint">{posting.location_text}</span>
      <span className="p-badges">
        {posting.closed_at && <Badge>Closed on {posting.closed_at.slice(0, 10)}</Badge>}
        {posting.recommendation && <RecommendationBadge recommendation={posting.recommendation} />}
        {show === 'screened_in' && posting.step === 'waiting_evaluation' && <Badge>Waiting for Evaluation</Badge>}
        {show === 'screened_in' && posting.step === 'triaged_first' && <Badge>Triaged before Evaluation</Badge>}
        {show === 'screened_in' && posting.step === 'applied_first' && <Badge>Application before Evaluation</Badge>}
        {show === 'screened_in' && posting.step === 'evaluation_failed' && <Badge tone="bad">Evaluation failed</Badge>}
        {posting.failed.map(({ question, score, needs }) => (
          <Badge key={question} tone="warn">
            {QUESTIONS[question]} {score.toFixed(2)}, needs {needs.toFixed(2)}
          </Badge>
        ))}
        {show === 'screened_out' && (
          <button
            type="button"
            aria-label={`Evaluate anyway: ${posting.title}`}
            disabled={evaluate.isPending}
            aria-busy={evaluate.isPending}
            onClick={() => evaluate.mutate({ path: { job_posting_id: posting.id } })}
          >
            {evaluate.isPending ? 'Queuing…' : 'Evaluate anyway'}
          </button>
        )}
      </span>
      {evaluate.isError && (
        <p role="alert">{refusal(evaluate.error) ?? 'Could not queue the Evaluation. Try again.'}</p>
      )}
    </li>
  )
}
