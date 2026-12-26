// PROTOTYPE (#256), throwaway. C: the Watchlist by what each company comes to. The groups lead,
// each says its numbers in words and shows more on request, and a company says only what is not
// zero. Built for deciding whom to keep.
import { useState } from 'react'
import { Loading } from '../Waiting'
import { About, companies, count, Definitions, EntryActions, SearchBox, StateBadges, WatchCompany } from './controls'
import { type Entry, type Group, type Page, type Stats, usePage, useParam } from './store'

const STEP = 10
const SECTIONS: { group: Group; title: string; why: string; sort: string }[] = [
  {
    group: 'attention',
    title: 'Needs attention',
    why: 'Their boards could not be pulled or checked. Rename or remove them here, or paste a board’s URL again.',
    sort: 'name',
  },
  {
    group: 'matches',
    title: 'With matches',
    why: 'At least one active posting screened in. Those with the most recommended to apply to, or maybe, come first.',
    sort: 'recommended',
  },
  {
    group: 'none_in',
    title: 'None screened in',
    why: 'They have active postings, but none meets your Screening Rules. The largest boards come first.',
    sort: 'active',
  },
  { group: 'nothing_active', title: 'Nothing active', why: 'Pulled without trouble, with no open posting now.', sort: 'name' },
  {
    group: 'rejected',
    title: 'Rejected by discovery',
    why: 'Discovery found these companies and rejected them on their first pull, as Aggregators, IT Services Firms or test boards. They are not pulled, and never checked again.',
    sort: 'name',
  },
]

export function VariantC() {
  const q = useParam('q') ?? ''
  // One request for how many there are of each; every section then asks for its own rows
  const page = usePage({ q, sort: 'name', desc: false, page: 1, page_size: 1 })
  const groups = page.data?.groups
  const total = page.data?.total ?? 0
  const sum = (stat: keyof Stats) => Object.values(groups ?? {}).reduce((all, each) => all + each[stat], 0)

  return (
    <section>
      <div className="w-bar">
        <h2>Watchlist</h2>
        <WatchCompany />
      </div>
      <SearchBox />
      {page.isPending && <Loading />}
      {page.isError && <p role="alert">Could not load the Watchlist.</p>}
      {groups && total === 0 && <p>{q ? `No company matches “${q}”.` : 'No companies watched yet.'}</p>}
      {groups && total > 0 && (
        <>
          <p className="c-lead">
            {q ? `${companies(total)} matching “${q}”, with` : `${companies(total)}, with`}{' '}
            <strong>{count(sum('active'))}</strong> active postings. <strong>{count(sum('screened_in'))}</strong> screened
            in, and <strong>{count(sum('recommended'))}</strong> of those are worth applying to, or maybe.
            {sum('waiting_screening') > 0 && ` ${count(sum('waiting_screening'))} wait for Screening.`}
            {sum('waiting_evaluation') > 0 && ` ${count(sum('waiting_evaluation'))} wait for Evaluation.`}
          </p>
          <Definitions />
          {SECTIONS.map((section) => {
            const found = groups[section.group]
            return found && <Section key={`${section.group} ${q}`} {...section} q={q} of={found.companies} />
          })}
        </>
      )}
    </section>
  )
}

function Section({ group, title, why, sort, q, of }: (typeof SECTIONS)[number] & { q: string; of: number }) {
  // All but the matches stay shut until asked for, unless a search brought them up
  const [size, setSize] = useState(STEP)
  const [open, setOpen] = useState(q !== '' || group === 'matches')
  return (
    <details className="c-section" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        <h3>
          {title} <span className={group === 'attention' ? 'bad' : undefined}>{count(of)}</span>
        </h3>
      </summary>
      <p className="hint">{why}</p>
      {open && <Rows q={q} group={group} sort={sort} size={size} more={() => setSize(size + STEP)} />}
    </details>
  )
}

function Rows({ q, group, sort, size, more }: { q: string; group: Group; sort: string; size: number; more: () => void }) {
  const page = usePage({ q, group, sort, desc: sort !== 'name', page: 1, page_size: size })
  const found: Page | undefined = page.data
  if (!found) return <Loading />
  const left = found.total - found.items.length
  return (
    <>
      <ul className="rows">
        {found.items.map((entry) => (
          <Company key={entry.id} entry={entry} />
        ))}
      </ul>
      <p className="c-more">
        {left > 0 && (
          <button type="button" onClick={more} aria-busy={page.isPlaceholderData}>
            Show {Math.min(STEP, left)} more
          </button>
        )}
        <span className="hint">
          Showing {count(found.items.length)} of {count(found.total)}
        </span>
      </p>
    </>
  )
}

function Company({ entry }: { entry: Entry }) {
  const [open, setOpen] = useState(false)
  const lead = entry.group === 'matches' ? entry.stats.recommended : null
  return (
    <li className="c-company" aria-label={entry.company_name}>
      {lead !== null && (
        <span className={lead === 0 ? 'c-number zero' : 'c-number'} title="Apply or maybe">
          {count(lead)}
        </span>
      )}
      <div>
        <strong>{entry.company_name}</strong> <StateBadges entry={entry} />
        <div className="hint">{inWords(entry)}</div>
        {open && (
          <div className="c-open">
            <About entry={entry} />
            <EntryActions entry={entry} />
          </div>
        )}
      </div>
      {entry.group === 'rejected' && !open && <EntryActions entry={entry} />}
      <button type="button" className="w-quiet" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? 'Less' : 'Details'}
      </button>
    </li>
  )
}

/** The company's numbers as a sentence that leaves out every zero. */
function inWords(entry: Entry): string {
  const s = entry.stats
  if (entry.group === 'rejected') return entry.board_decision?.reason ?? ''
  if (entry.group === 'attention') return entry.last_pull_error ?? (s.closed > 0 ? `${count(s.closed)} closed` : 'No longer pulled')
  const parts = [
    s.recommended > 0 && `${count(s.recommended)} apply or maybe`,
    s.screened_in > 0 && `${count(s.screened_in)} screened in of ${count(s.active)} active`,
    s.screened_in === 0 && s.active > 0 && `${count(s.active)} active`,
    s.waiting_screening > 0 && `${count(s.waiting_screening)} waiting for Screening`,
    s.waiting_evaluation > 0 && `${count(s.waiting_evaluation)} waiting for Evaluation`,
    s.acted_first > 0 && `${count(s.acted_first)} you acted on first`,
    s.evaluation_failed > 0 && `${count(s.evaluation_failed)} failed to be evaluated`,
    s.closed > 0 && `${count(s.closed)} closed`,
  ].filter(Boolean)
  return parts.join(' · ') || 'No postings'
}
