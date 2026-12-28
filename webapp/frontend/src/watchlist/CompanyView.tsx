import { useMutation } from '@tanstack/react-query'
import { type FormEvent, type RefObject, useState } from 'react'
import { age } from '../age'
import {
  addRejectedCompanyAnywayMutation,
  removeFromWatchlistMutation,
  renameWatchlistEntryMutation,
} from '../api/@tanstack/react-query.gen'
import type { WatchlistCompanyRead } from '../api/types.gen'
import { Badge } from '../Badge'
import { refusal } from '../refusal'
import { CompanyLogo } from './CompanyLogo'
import { CompanyPostings } from './CompanyPostings'
import { StateBadges } from './StateBadges'
import { useRefresh } from './useRefresh'
import { count, type PostingTab, type Scroll, type View } from './view'

/** One company: its numbers, what the user can do with it, and the postings pulled for it. */
export function CompanyView({
  company,
  tab,
  find,
  returnTo,
  onChange,
  onLeave,
  leavesOnceAdded,
}: {
  company: WatchlistCompanyRead
  tab: PostingTab
  find: string
  returnTo: RefObject<Scroll | null>
  onChange: (changes: Partial<View>, leftAt?: Scroll) => void
  onLeave: (companyId: number) => void
  leavesOnceAdded: boolean // the list holds only rejected companies
}) {
  const rejected = company.status === 'rejected_by_discovery'
  const { active, closed } = company.stats
  // As it was, back from a posting
  const [explained, setExplained] = useState(
    () => returnTo.current?.company === company.id && returnTo.current.explained,
  )
  return (
    <article>
      <header className="company-header">
        <CompanyLogo url={company.logo_url} name={company.company_name} />
        <h3>{company.company_name}</h3>
        <span className="badges">
          <Badge>{company.ats_label}</Badge>
          {rejected && <Badge tone="warn">Rejected by discovery</Badge>}
          <StateBadges company={company} />
          {company.status === 'active' && !company.verified && company.last_pull_at !== null && (
            <Badge tone="warn">Unverified</Badge>
          )}
        </span>
      </header>
      <About company={company} />
      {rejected ? (
        <AddAnyway company={company} onAdded={leavesOnceAdded ? () => onLeave(company.id) : undefined} />
      ) : (
        <>
          <RenameOrRemove company={company} onRemoved={() => onLeave(company.id)} />
          <Numbers stats={company.stats} />
          <Definitions open={explained} onToggle={setExplained} />
        </>
      )}
      {active + closed > 0 && (
        <CompanyPostings
          company={company}
          tab={tab}
          find={find}
          explained={explained}
          returnTo={returnTo}
          onChange={onChange}
        />
      )}
    </article>
  )
}

/** The board, who added it and when, when it was last pulled, and what is wrong with it. */
function About({ company }: { company: WatchlistCompanyRead }) {
  const search = company.discovered_by
  return (
    <>
      <p className="hint">
        {company.ats_board} · {company.origin === 'manual' ? 'added by you' : 'found by discovery'}
        {search && ` (${search.target_title} · ${search.location_word})`}{' '}
        {age(company.discovered_at ?? company.added_at)}
        {company.last_pull_at !== null && ` · last pull ${age(company.last_pull_at)}`}
      </p>
      {company.status === 'rejected_by_discovery' && (
        <>
          <p>{company.board_decision?.reason}</p>
          <p className="hint">
            Discovery found this company and rejected it on its first pull. It is not pulled, and
            never checked again.
          </p>
        </>
      )}
      {company.last_pull_error !== null && <p className="pull-error">{company.last_pull_error}</p>}
      {company.status === 'broken' && (
        <p className="hint">
          Its pull failed 7 times in a row, so it is no longer pulled and its open Job Postings were
          closed. Paste its URL again to give it another try.
        </p>
      )}
    </>
  )
}

function AddAnyway({ company, onAdded }: { company: WatchlistCompanyRead; onAdded?: () => void }) {
  const refresh = useRefresh()
  const add = useMutation({
    ...addRejectedCompanyAnywayMutation(),
    onSuccess: () => {
      onAdded?.()
      return refresh()
    },
  })
  return (
    <div className="actions">
      <button
        type="button"
        onClick={() => add.mutate({ path: { entry_id: company.id } })}
        disabled={add.isPending}
        aria-busy={add.isPending}
      >
        {add.isPending ? 'Adding…' : 'Add anyway'}
      </button>
      {add.isError && (
        <p role="alert">{refusal(add.error) ?? 'Could not add the company. Try again.'}</p>
      )}
    </div>
  )
}

function RenameOrRemove({
  company,
  onRemoved,
}: {
  company: WatchlistCompanyRead
  onRemoved: () => void
}) {
  const refresh = useRefresh()
  const [editedName, setEditedName] = useState<string | null>(null)
  const rename = useMutation({
    ...renameWatchlistEntryMutation(),
    onSuccess: () => {
      setEditedName(null)
      return refresh()
    },
  })
  const remove = useMutation({
    ...removeFromWatchlistMutation(),
    onSuccess: () => {
      onRemoved()
      return refresh()
    },
  })
  const path = { entry_id: company.id }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (editedName !== null) rename.mutate({ path, body: { company_name: editedName } })
  }

  function confirmRemove() {
    const question = `Stop watching ${company.company_name}? Its stored Job Postings are kept.`
    if (window.confirm(question)) remove.mutate({ path })
  }

  if (editedName !== null) {
    return (
      <form className="actions" onSubmit={submit}>
        <input
          autoFocus
          aria-label="Company name"
          required
          value={editedName}
          onChange={(event) => setEditedName(event.target.value)}
        />
        <button
          type="submit"
          disabled={
            rename.isPending || editedName.trim() === '' || editedName.trim() === company.company_name
          }
          aria-busy={rename.isPending}
        >
          {rename.isPending ? 'Saving…' : 'Save'}
        </button>
        <button type="button" onClick={() => setEditedName(null)}>
          Cancel
        </button>
        {rename.isError && <p role="alert">Could not rename. Try again.</p>}
      </form>
    )
  }
  return (
    <div className="actions">
      <button
        type="button"
        onClick={() => {
          rename.reset()
          setEditedName(company.company_name)
        }}
      >
        Rename
      </button>
      <button
        type="button"
        onClick={confirmRemove}
        disabled={remove.isPending}
        aria-busy={remove.isPending}
      >
        Remove
      </button>
      {remove.isError && <p role="alert">Could not remove. Try again.</p>}
    </div>
  )
}

/** The numbers as the steps a posting takes, each with where the others went. */
function Numbers({ stats }: { stats: WatchlistCompanyRead['stats'] }) {
  return (
    <ol className="company-steps" aria-label="Its postings in numbers">
      <Step n={stats.active} label="active" notes={[[stats.closed, 'closed, not counted']]} />
      <Step
        n={stats.screened_in}
        label="screened in"
        notes={[
          [stats.screened_out, 'screened out'],
          [stats.waiting_for_screening, 'waiting for Screening'],
        ]}
      />
      <Step
        n={stats.evaluated}
        label="evaluated"
        notes={[
          [stats.waiting_for_evaluation, 'waiting for Evaluation'],
          [stats.acted_on_first, 'you acted on first'],
          [stats.evaluation_failed, 'failed'],
        ]}
      />
      <Step
        n={stats.recommended}
        label="apply or maybe"
        notes={[[stats.evaluated - stats.recommended, 'to skip']]}
      />
    </ol>
  )
}

function Step({ n, label, notes }: { n: number; label: string; notes: [number, string][] }) {
  return (
    <li>
      <span className={n === 0 ? 'zero' : undefined}>{count(n)}</span> {label}
      {notes.map(
        ([n, note]) =>
          n > 0 && (
            <small key={note}>
              {count(n)} {note}
            </small>
          ),
      )}
    </li>
  )
}

const DEFINITIONS: { term: string; meaning: string }[] = [
  {
    term: 'Active',
    meaning: 'Postings still on the board. Every other number counts only these, except Closed.',
  },
  {
    term: 'Waiting for Screening',
    meaning: 'Not screened yet on their current text and Screening Rules, or due a Focus check.',
  },
  { term: 'Screened out', meaning: 'Screened, and did not meet the Screening Rules.' },
  { term: 'Screened in', meaning: 'Met the Screening Rules, or you chose to evaluate them anyway.' },
  {
    term: 'Waiting for Evaluation',
    meaning: 'Screened in, with the Evaluation under way or still to come.',
  },
  {
    term: 'You acted on first',
    meaning:
      'Screened in, but you triaged it or started an Application before its Evaluation, so it gets none unless you ask for one.',
  },
  {
    term: 'Failed',
    meaning: 'Screened in, but the Evaluation failed. It is not tried again by itself.',
  },
  { term: 'Evaluated', meaning: 'Screened in, with a finished Evaluation.' },
  { term: 'Apply or maybe', meaning: 'Evaluated, and the recommendation is to apply, or maybe.' },
  { term: 'Closed', meaning: 'Postings no longer on the board.' },
]

function Definitions({ open, onToggle }: { open: boolean; onToggle: (open: boolean) => void }) {
  return (
    <details open={open} onToggle={(event) => onToggle(event.currentTarget.open)}>
      <summary>What the numbers mean</summary>
      <dl className="facts">
        {DEFINITIONS.map(({ term, meaning }) => (
          <div key={term}>
            <dt>{term}</dt>
            <dd>{meaning}</dd>
          </div>
        ))}
      </dl>
    </details>
  )
}
