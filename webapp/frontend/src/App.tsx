import { useQuery } from '@tanstack/react-query'
import { Fragment, type ReactNode, useEffect, useState } from 'react'
import { AddPosting } from './AddPosting'
import { getSetupOptions } from './api/@tanstack/react-query.gen'
import { ApplicationPage, ApplicationsPage } from './ApplicationPage'
import { AppVersion } from './AppVersion'
import { ClippingPage } from './ClippingPage'
import { CostsPage } from './CostsPage'
import { DealBreakersPage } from './DealBreakersPage'
import { DOCUMENTS, type DocumentKind, DocumentPage } from './DocumentPage'
import { JobPostingPage } from './JobPostingPage'
import { PostingLists } from './PostingLists'
import { ScreeningRulesPage } from './ScreeningRulesPage'
import { SearchesPage } from './SearchesPage'
import { ScreeningBanner } from './ScreeningBanner'
import { SETTINGS_HREF, sectionAt } from './settings/sections'
import { SettingsPage } from './settings/SettingsPage'
import { SetupScreen } from './settings/SetupScreen'
import { WaitBanner } from './WaitBanner'
import { Loading } from './Waiting'
import { WatchlistPage } from './WatchlistPage'
import './prototype/prototype.css'
import { PrototypeSwitcher, useVariant } from './prototype/Switcher'
import { VariantA, VariantD } from './prototype/VariantA'
import { VariantB } from './prototype/VariantB'
import { VariantC } from './prototype/VariantC'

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
  page: <PrototypeWatchlist />,
}

const SEARCHES: NavPage = {
  hash: '#/searches',
  label: 'Searches',
  glyph: '⌕',
  page: <SearchesPage />,
}

const SETTINGS: NavPage = {
  hash: SETTINGS_HREF,
  label: 'Settings',
  glyph: '⚙',
  page: <SettingsPage section="discover" />,
}

/** PROTOTYPE (#256): four variants of the Watchlist page, switchable via `?variant=`, on the
 * existing `#/watchlist` route. */
function PrototypeWatchlist() {
  const variant = useVariant()
  return (
    <>
      {variant === 'now' && <WatchlistPage />}
      {variant === 'A' && <VariantA />}
      {variant === 'D' && <VariantD />}
      {variant === 'B' && <VariantB />}
      {variant === 'C' && <VariantC />}
      <PrototypeSwitcher />
    </>
  )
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
      SETTINGS,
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

/** The page an address opens, and the one it lights up in the navigation. `key` tells one page
 * from another: the sections of Settings are one page. */
function pageAt(hash: string): { key: string; owner: NavPage; page: ReactNode } {
  const record = recordPage(hash)
  if (record) return { key: hash, ...record }
  const section = sectionAt(hash)
  if (section) {
    return { key: SETTINGS.hash, owner: SETTINGS, page: <SettingsPage section={section} /> }
  }
  const owner = PAGES.find((page) => page.hash === hash) ?? JOB_POSTINGS
  return { key: owner.hash, owner, page: owner.page }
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

function Shell() {
  const hash = useHash()
  const current = pageAt(hash)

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
                  {page.label}
                </a>
              ))}
            </div>
          ))}
        </nav>
        <AppVersion />
      </header>
      <main className="content">
        <WaitBanner />
        <ScreeningBanner />
        {/* Keyed so that moving between pages never carries one page's state into another */}
        <Fragment key={current.key}>{current.page}</Fragment>
      </main>
      <AddPosting />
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
