import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

const layouts = { A: 'Split view', B: 'Brief', C: 'Reader' }
export type Layout = keyof typeof layouts
const keys = Object.keys(layouts) as Layout[]
const examples = {
  review: 'Long description',
  conflict: 'Disqualified',
  title: 'Title failed',
  location: 'Location failed',
  focus: 'Focus failed',
  retained: 'Focus only',
  failed: 'Evaluation failed',
  ranges: 'Multiple salaries',
}
const simulations = {
  anyway: 'Evaluate anyway',
  repeat: 'Screening history',
  unscreened: 'Unscreened',
  pending: 'Screening waiting',
  manual: 'Manual Entry',
  queued: 'Evaluation queued',
  running: 'Evaluation running',
  waiting: 'Evaluation waiting',
  stuck: 'Evaluation stuck',
  outdated: 'Outdated',
  none: 'No Evaluation',
  applied: 'Application & notes',
  closed: 'Closed',
}

const params = () => new URLSearchParams(location.search)

export function scenarioFor(id: number) {
  return params().get('on') === String(id) ? (params().get('case') ?? '') : ''
}

export function useLayout() {
  const start = params().get('variant') as Layout
  return useState<Layout>(keys.includes(start) ? start : 'A')
}

export function PrototypeSwitcher({
  layout,
  change,
  id,
}: {
  layout: Layout
  change: (v: Layout) => void
  id: number
}) {
  const { data: ids = {} } = useQuery<Record<string, number>>({
    queryKey: ['prototype-examples'],
    staleTime: Infinity,
    queryFn: () => fetch('/api/prototype/examples').then((r) => r.json()),
  })
  function cycle(step: number) {
    const next = keys[(keys.indexOf(layout) + step + keys.length) % keys.length]
    const url = new URL(location.href)
    url.searchParams.set('variant', next)
    history.replaceState(null, '', url)
    change(next)
    window.scrollTo(0, 0)
  }
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.altKey ||
        e.ctrlKey ||
        e.shiftKey ||
        e.metaKey ||
        document.querySelector('dialog[open]') ||
        (e.target instanceof HTMLElement &&
          (e.target.isContentEditable || e.target.closest('input, textarea, select')))
      )
        return
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault()
        cycle(e.key === 'ArrowRight' ? 1 : -1)
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })
  function pick(name: string) {
    const target = ids[name] || (name === 'anyway' ? ids.focus : ids.review) || id
    const url = new URL(location.href)
    url.searchParams.set('case', name)
    url.searchParams.set('on', String(target))
    url.hash = '/job-postings/' + target
    location.assign(url)
  }
  const scenario = scenarioFor(id)
  const selected = scenario || Object.keys(examples).find((k) => ids[k] === id) || ''
  return (
    <aside className="proto-switch" aria-label="Prototype controls">
      <button aria-label="Previous layout" onClick={() => cycle(-1)}>
        ←
      </button>
      <strong>
        <small>Prototype</small>
        {layout} · {layouts[layout]}
      </strong>
      <button aria-label="Next layout" onClick={() => cycle(1)}>
        →
      </button>
      <label>
        <small>{selected in simulations ? 'Simulated' : 'Snapshot'} · local edits</small>
        <select
          aria-label="Try a posting or simulated state"
          value={selected}
          onChange={(e) => pick(e.target.value)}
        >
          {!selected && <option value="">Posting #{id}</option>}
          <optgroup label="Snapshot">
            {Object.entries(examples)
              .filter(([k]) => ids[k])
              .map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
          </optgroup>
          <optgroup label="Simulated on snapshot">
            {Object.entries(simulations).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </optgroup>
        </select>
      </label>
      <button
        title="Reset simulated changes"
        aria-label="Reset simulated changes"
        onClick={() => location.reload()}
      >
        ↺
      </button>
    </aside>
  )
}
