import { useQuery } from '@tanstack/react-query'
import { Fragment, type ReactNode, useEffect, useState } from 'react'
import { AddPosting } from './AddPosting'
import { getSetupOptions } from './api/@tanstack/react-query.gen'
import { ApplicationPage, ApplicationsPage } from './ApplicationPage'
import { ClippingPage } from './ClippingPage'
import { CostsPage } from './CostsPage'
import { DealBreakersPage } from './DealBreakersPage'
import { DOCUMENTS, type DocumentKind, DocumentPage } from './DocumentPage'
import { JobPostingPage } from './JobPostingPage'
import { PostingLists } from './PostingLists'
import { ScreeningRulesPage } from './ScreeningRulesPage'
import { SearchesPage } from './SearchesPage'
import { SettingsPage, SetupScreen } from './SettingsPage'
import { ScreeningBanner } from './ScreeningBanner'
import { WaitBanner } from './WaitBanner'
import { Loading } from './Waiting'
import { WatchlistPage } from './WatchlistPage'
import './prototype/prototype.css'
import { useData } from './prototype/store'
import { PrototypeSwitcher, variant } from './prototype/Switcher'
import { VariantA } from './prototype/VariantA'
import { VariantB } from './prototype/VariantB'
import { VariantC } from './prototype/VariantC'
import { VariantD, homeProblems } from './prototype/VariantD'

type NavPage = { hash: string; label: string; glyph: string; page: ReactNode }

const JOB_POSTINGS: NavPage = {
  hash: '#/',
  label: 'Job Postings',
  glyph: '◎',
  page: <PostingLists />,
}

const APPLICATIONS: NavPage = {
  hash: '#/applications',
  label: 'Applications',
  glyph: '➤',
  page: <ApplicationsPage />,
}

const WATCHLIST: NavPage = {
  hash: '#/watchlist',
  label: 'Watchlist',
  glyph: '◉',
  page: <WatchlistPage />,
}

const SEARCHES: NavPage = {
  hash: '#/searches',
  label: 'Searches',
  glyph: '⌕',
  page: <SearchesPage />,
}

/** The main navigation, grouped by what the pages are about. */
const GROUPS: { label: string; pages: NavPage[] }[] = [
  {
    label: 'Scouting',
    pages: [JOB_POSTINGS, APPLICATIONS, WATCHLIST, SEARCHES],
  },
  {
    label: 'About you',
    pages: [
      documentPage('career-profile', '☰'),
      documentPage('preferences', '♡'),
      { hash: '#/deal-breakers', label: 'Deal Breakers', glyph: '⊘', page: <DealBreakersPage /> },
      {
        hash: '#/screening-rules',
        label: 'Screening Rules',
        glyph: '▽',
        page: <ScreeningRulesPage />,
      },
    ],
  },
  { label: 'Writing', pages: [documentPage('writing-guide', '✎')] },
  {
    label: 'App',
    pages: [
      { hash: '#/costs', label: 'Costs', glyph: '$', page: <CostsPage /> },
      { hash: '#/settings', label: 'Settings', glyph: '⚙', page: <SettingsPage /> },
    ],
  },
]

const PAGES = GROUPS.flatMap((group) => group.pages)

function documentPage(kind: DocumentKind, glyph: string): NavPage {
  return { hash: `#/${kind}`, label: DOCUMENTS[kind].title, glyph, page: <DocumentPage kind={kind} /> }
}

/** Pages for one record, reached by link rather than from the navigation; each lights up the
 * page it belongs to. */
const RECORD_PAGES: [RegExp, NavPage, (id: number) => ReactNode][] = [
  [/^#\/clippings\/(\d+)$/, JOB_POSTINGS, (id) => <ClippingPage id={id} />],
  [/^#\/job-postings\/(\d+)$/, JOB_POSTINGS, (id) => <JobPostingPage id={id} />],
  [/^#\/applications\/(\d+)$/, APPLICATIONS, (id) => <ApplicationPage id={id} />],
]

function recordPage(hash: string): { owner: NavPage; page: ReactNode } | null {
  for (const [pattern, owner, page] of RECORD_PAGES) {
    const match = pattern.exec(hash)
    if (match) return { owner, page: page(Number(match[1])) }
  }
  return null
}

/** Until a Provider and a default model for every step are set up, every route shows the setup
 * screen and nothing else. */
export default function App() {
  const setup = useQuery(getSetupOptions())
  if (setup.isPending) return <Loading />
  if (setup.isError) return <p role="alert">Could not reach the app. Reload to try again.</p>
  if (!setup.data.has_provider || !setup.data.has_defaults) {
    return <SetupScreen hasProvider={setup.data.has_provider} />
  }
  return <Shell />
}

/** PROTOTYPE (#214): the page a variant shows for a route, or null to show the app's own. */
function prototypePage(page: string, sub: string): ReactNode {
  if (variant === 'D' && ['#/searches', '#/screening-rules', '#/costs', '#/settings'].includes(page))
    return <VariantD page={page} sub={sub} />
  if (page !== '#/settings') return null
  if (variant === 'A') return <VariantA sub={sub} />
  if (variant === 'B') return <VariantB sub={sub} />
  if (variant === 'C') return <VariantC sub={sub} />
  return null
}

function Shell() {
  const full = useHash()
  // PROTOTYPE (#214): a page may have a part of its own, as in #/settings/models
  const split = /^(#\/(?:settings|searches|screening-rules|costs))(?:\/(.*))?$/.exec(full)
  const hash = split?.[1] ?? full
  const sub = split?.[2] ?? ''
  const marks = homeProblems(useData())
  useEffect(() => {
    if (variant !== 'C') window.scrollTo(0, 0)
  }, [sub])
  const record = recordPage(hash)
  const navPage = PAGES.find((page) => page.hash === hash) ?? JOB_POSTINGS
  const current = record
    ? { hash, owner: record.owner, page: record.page }
    : { hash: navPage.hash, owner: navPage, page: navPage.page }

  return (
    <div className="shell">
      <header className="sidebar">
        <a className="brand" href="#/" aria-label="Job Scout">
          <span className="brand-mark" aria-hidden="true">
            ◆
          </span>{' '}
          <span className="brand-text">Job Scout</span>
        </a>
        <nav aria-label="Main">
          {GROUPS.map((group) => (
            <div key={group.label} className="nav-group">
              <div className="nav-group-label">{group.label}</div>
              {group.pages.map((page) => (
                <a
                  key={page.hash}
                  href={page.hash}
                  aria-current={page === current.owner ? 'page' : undefined}
                >
                  <span className="nav-glyph" aria-hidden="true">
                    {page.glyph}
                  </span>
                  {variant === 'D' && page.hash === '#/settings' ? 'Models & keys' : page.label}
                  {variant === 'D' && (marks[page.hash]?.length ?? 0) > 0 && (
                    <span className={`p-dot ${marks[page.hash]?.some((p) => p.tone === 'bad') ? 'bad' : 'warn'}`}>
                      {marks[page.hash]?.length}
                    </span>
                  )}
                </a>
              ))}
            </div>
          ))}
        </nav>
      </header>
      <main className="content">
        <WaitBanner />
        <ScreeningBanner />
        {/* Keyed so that moving between pages never carries one page's state into another */}
        <Fragment key={current.hash}>{prototypePage(current.hash, sub) ?? current.page}</Fragment>
      </main>
      <AddPosting />
      <PrototypeSwitcher />
    </div>
  )
}

function useHash(): string {
  const [hash, setHash] = useState(window.location.hash || '#/')
  useEffect(() => {
    const update = () => setHash(window.location.hash || '#/')
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  return hash
}
