import { type ReactNode, useEffect, useRef, useState } from 'react'
import type { EvaluationRead, EvidenceMatch, JobPostingDetailRead } from '../api/types.gen'
import { type Highlight, Highlighted, passageAt, quoteKey } from '../Highlighted'
import { highlightsOf, textOf } from './evaluations'

// Where the page is one column, as in index.css: a finding and the description are then never in
// view together
const ONE_COLUMN = '(max-width: 66rem)'

/** The quotes of the posting's current Evaluation: where each is in the posting, and the one
 * the user picked, if any. */
export type Evidence = {
  field: (name: EvidenceMatch['field']) => ReactNode
  picked: Highlight | null
  beside: boolean // whether it is shown in the description, rather than over the page
  // Whether a quote has a place in the text the page has
  isPlaced: (key: string) => boolean
  pick: (key: string, button: HTMLElement) => void
  clear: () => void
  passage: ReactNode // the picked quote over the page, where it cannot be shown beside it
}

type Pick = { evaluation: number; key: string; button: HTMLElement; over: boolean }

export function useEvidence(
  posting: JobPostingDetailRead,
  current: EvaluationRead | undefined,
): Evidence {
  const [pick, setPick] = useState<Pick | null>(null)
  const highlights =
    current && textOf(posting, current) === 'judged' ? highlightsOf(current, posting.company) : []
  // A quote of an earlier Evaluation, or of a text changed since, is no longer picked
  const picked =
    (pick?.evaluation === current?.id && highlights.find((each) => each.key === pick?.key)) || null

  const field = (name: EvidenceMatch['field']) => (
    <Highlighted
      text={posting[name] ?? ''}
      highlights={highlights.filter((each) => each.match.field === name)}
      active={picked?.key ?? null}
    />
  )
  return {
    field,
    picked,
    beside: picked !== null && pick?.over === false,
    isPlaced: (key) => highlights.some((each) => each.key === key),
    pick: (key, button) => {
      const found = highlights.find((each) => each.key === key)
      if (!current || !found || picked?.key === key) return setPick(null)
      const over = found.match.field !== 'description' || window.matchMedia(ONE_COLUMN).matches
      setPick({ evaluation: current.id, key, button, over })
    },
    clear: () => {
      pick?.button.focus()
      setPick(null)
    },
    passage: pick?.over && picked && (
      <Passage
        key={picked.key}
        text={posting[picked.match.field] ?? ''}
        picked={picked}
        button={pick.button}
        onClose={() => setPick(null)}
      >
        {field(picked.match.field)}
      </Passage>
    ),
  }
}

const FIELDS: Record<EvidenceMatch['field'], string> = {
  title: 'Title',
  company: 'Company',
  location_text: 'Location',
  description: 'Description',
}

/** One quote and the field it is in, over the page. Closed any way, it gives the focus back to
 * the button that opened it. */
function Passage({
  text,
  picked,
  button,
  onClose,
  children,
}: {
  text: string // of the field
  picked: Highlight
  button: HTMLElement
  onClose: () => void
  children: ReactNode // the field, highlighted
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const opened = dialog.current!
    if (!opened.open) opened.showModal()
    scrollWithin(opened.querySelector<HTMLElement>('.passage-field')!)
    return () => button.focus()
  }, [button])

  return (
    <dialog
      ref={dialog}
      className="overlay"
      aria-label="The quote in the posting"
      onClose={onClose}
      // Only a click on the backdrop lands on the dialog itself; its content fills it
      onClick={(event) => event.target === dialog.current && dialog.current.close()}
    >
      <div className="overlay-body passage">
        <button
          type="button"
          className="overlay-close"
          aria-label="Close"
          onClick={() => dialog.current?.close()}
        >
          ×
        </button>
        <p className="passage-label">{picked.label}</p>
        <blockquote>{passageAt(text, picked.match)}</blockquote>
        <h3>{FIELDS[picked.match.field]}</h3>
        <div
          className="passage-field description"
          tabIndex={0}
          role="region"
          aria-label={FIELDS[picked.match.field]}
        >
          {children}
        </div>
      </div>
    </dialog>
  )
}

/** The posting's description, which stays in view beside the findings and scrolls to the quote
 * picked there. */
export function Reader({ evidence, children }: { evidence: Evidence; children: ReactNode }) {
  const text = useRef<HTMLDivElement>(null)
  const { picked, beside, clear } = evidence
  const shown = beside ? picked : null
  const key = shown?.key
  useEffect(() => {
    if (key && text.current) scrollWithin(text.current)
  }, [key])

  return (
    <section className="reader">
      <div className="reader-head">
        <h3>Description</h3>
        {shown && (
          <button type="button" onClick={clear}>
            Clear selection
          </button>
        )}
      </div>
      <div role="status" className="reader-picked">
        {shown?.label}
      </div>
      <div ref={text} className="reader-text" tabIndex={0} role="region" aria-label="Description">
        {children}
      </div>
    </section>
  )
}

/** Scroll a box to the quote picked in it, a third of the way down, and the page only as far as
 * it takes to see it. */
function scrollWithin(box: HTMLElement) {
  const mark = box.querySelector('mark.active')
  if (!mark) return
  box.scrollTop +=
    mark.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientHeight / 3
  mark.scrollIntoView({ block: 'nearest' })
}

/** The posting's words a verdict or flag rests on, each a way to where they are in it. */
export function Quotes({
  passages,
  quoteOf,
  evidence,
}: {
  passages: string[]
  quoteOf: string // the verdict or flag the quotes support
  evidence: Evidence
}) {
  if (passages.length === 0) return null
  const { isPlaced, pick, picked } = evidence
  return (
    <ul className="quotes">
      {passages.map((passage, index) => {
        const key = quoteKey(quoteOf, index)
        return (
          <li key={index}>
            {isPlaced(key) ? (
              <button
                type="button"
                className="quote"
                title="Show it in the posting"
                aria-pressed={picked?.key === key}
                onClick={(event) => pick(key, event.currentTarget)}
              >
                “{passage}”
              </button>
            ) : (
              <q>{passage}</q>
            )}
          </li>
        )
      })}
    </ul>
  )
}
