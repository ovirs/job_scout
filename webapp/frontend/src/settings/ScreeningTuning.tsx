import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import {
  getScreeningQueryKey,
  saveDiscoveryThresholdsMutation,
  savePostingThresholdsMutation,
  switchScreeningModelMutation,
} from '../api/@tanstack/react-query.gen'
import { previewPostingThresholds } from '../api/sdk.gen'
import type { PostingThresholdsBody, ScreeningRead, ThresholdsPreviewRead } from '../api/types.gen'
import { costText } from '../ModelPrices'
import { refusal } from '../refusal'

const PREVIEW = 'thresholds-preview'
const TYPING_MS = 300

/** Thresholds as typed over those saved: what each field shows, and the numbers once every
 * field holds one from 0 to 1. */
function useThresholds<Name extends string>(saved: Record<Name, number>) {
  const [typed, setTyped] = useState<Partial<Record<Name, string>>>({})
  const names = Object.keys(saved) as Name[]
  const shown = (name: Name) => typed[name] ?? String(saved[name])
  const valid = names.every((name) => {
    const value = Number(shown(name))
    return shown(name).trim() !== '' && value >= 0 && value <= 1
  })
  const values = Object.fromEntries(names.map((name) => [name, Number(shown(name))])) as Record<
    Name,
    number
  >
  return {
    shown,
    values,
    valid,
    changed: valid && names.some((name) => values[name] !== saved[name]),
    type: (name: Name, value: string) => setTyped((before) => ({ ...before, [name]: value })),
    clear: () => setTyped({}),
  }
}

function ThresholdField({
  label,
  value,
  shipped,
  disabled,
  onChange,
}: {
  label: string
  value: string
  shipped: number
  disabled: boolean
  onChange: (value: string) => void
}) {
  return (
    <label>
      {label}
      <input
        type="number"
        min={0}
        max={1}
        step={0.01}
        required
        disabled={disabled}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <span className="hint">Default {shipped.toFixed(2)}</span>
    </label>
  )
}

/** The value once it has stayed the same for a moment. */
function useSettled(value: string | null): string | null {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), TYPING_MS)
    return () => clearTimeout(timer)
  }, [value])
  return settled
}

/** What the user is asked to confirm: thresholds, over those saved then, and what saving them
 * would do. */
type Asked = {
  saved: PostingThresholdsBody
  thresholds: PostingThresholdsBody
  preview: ThresholdsPreviewRead
}

function same(a: PostingThresholdsBody, b: PostingThresholdsBody): boolean {
  return a.title === b.title && a.location === b.location && a.focus === b.focus
}

function previewOptions(thresholds: PostingThresholdsBody) {
  return {
    queryKey: [PREVIEW, thresholds],
    queryFn: async () => {
      const { data } = await previewPostingThresholds({ body: thresholds, throwOnError: true })
      return data
    },
  }
}

/** The posting thresholds, with what saving those on screen would do. A save that calls for
 * new Focus checks asks first, and confirms only the checks it showed. */
export function PostingThresholdsForm({ screening }: { screening: ScreeningRead }) {
  const queryClient = useQueryClient()
  const form = useThresholds<keyof PostingThresholdsBody>(screening.posting_thresholds)
  const typed = form.changed ? JSON.stringify(form.values) : null
  const settled = useSettled(typed)
  const settledValues = settled === null ? null : (JSON.parse(settled) as PostingThresholdsBody)
  const preview = useQuery({
    ...previewOptions(settledValues ?? screening.posting_thresholds),
    enabled: form.changed && settledValues !== null,
    placeholderData: (previous) => previous,
  })
  // What the form shows now, for a save that waited for its look
  const shown = useRef(form.values)
  useEffect(() => {
    shown.current = form.values
  })
  // The Focus checks the user is asked about, until confirmed or cancelled
  const [asked, setAsking] = useState<Asked | null>(null)
  // The question stands only while it is about what the form shows: thresholds saved elsewhere
  // meanwhile, in another tab, change the fields not typed in, and what a save would do; and
  // what it costs is worked out for one tier of the Google key
  const asking =
    asked !== null &&
    same(asked.thresholds, form.values) &&
    same(asked.saved, screening.posting_thresholds) &&
    asked.preview.google_paid_tier === screening.google_paid_tier
      ? asked
      : null
  // Whether a save was refused because it would do more than was shown
  const [outdated, setOutdated] = useState(false)
  const save = useMutation(savePostingThresholdsMutation())
  const check = useMutation({
    mutationFn: async (thresholds: PostingThresholdsBody) => {
      const options = previewOptions(thresholds)
      // A look still under way may be from before a change, so its answer is not waited for
      await queryClient.cancelQueries({ queryKey: options.queryKey, exact: true })
      const now = await queryClient.fetchQuery({ ...options, staleTime: 0 })
      if (now.google_paid_tier !== screening.google_paid_tier) {
        // Set meanwhile, in another tab: the question stands once the page knows of it
        await queryClient.invalidateQueries({ queryKey: getScreeningQueryKey() })
      }
      return now
    },
  })
  const shipped = screening.models.find((each) => each.model === screening.model)?.posting
  const busy = check.isPending || save.isPending

  function field(name: keyof PostingThresholdsBody, label: string) {
    return (
      <ThresholdField
        label={label}
        value={form.shown(name)}
        shipped={shipped?.[name] ?? screening.posting_thresholds[name]}
        // What is being checked or saved is what stays on screen
        disabled={busy}
        onChange={(value) => {
          form.type(name, value)
          setAsking(null)
          setOutdated(false)
          save.reset()
          check.reset()
        }}
      />
    )
  }

  /** Looks afresh at what saving would do, and asks about its Focus checks if there are any;
   * whether it did. */
  async function askAbout(thresholds: PostingThresholdsBody): Promise<boolean> {
    const now = await check.mutateAsync(thresholds)
    if (now.model !== screening.model) {
      // Switched meanwhile, in another tab: the form starts over with that model's thresholds
      await queryClient.invalidateQueries()
      return true
    }
    setAsking(
      now.focus_checks.length > 0
        ? { saved: screening.posting_thresholds, thresholds, preview: now }
        : null,
    )
    return now.focus_checks.length > 0
  }

  async function saveConfirmed(thresholds: PostingThresholdsBody, confirmed: number[]) {
    try {
      await save.mutateAsync({
        body: { ...thresholds, model: screening.model, confirmed_focus_checks: confirmed },
      })
    } catch (error) {
      if (refusal(error) !== null) {
        setOutdated(true)
        await askAbout(thresholds)
      }
      return
    }
    setAsking(null)
    setOutdated(false)
    await queryClient.invalidateQueries()
    form.clear()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!form.changed || busy) return
    setOutdated(false)
    const thresholds = form.values
    try {
      if (await askAbout(thresholds)) return
      if (same(shown.current, thresholds)) await saveConfirmed(thresholds, [])
      else setOutdated(true)
    } catch {
      // Said below, from the mutation that failed
    }
  }

  const shownPreview = asking?.preview ?? preview.data
  const checks = asking?.preview.focus_checks ?? []
  return (
    <form onSubmit={submit} aria-label="Posting Screening">
      <h4>Posting Screening</h4>
      <p>
        The score each question must reach for a pulled posting to screen in, from 0 to 1. Where
        its Target Title has Focuses, the best of their scores counts. Changes are judged from the
        scores postings already have, so previewing them costs nothing.
      </p>
      {field('title', 'Title')}
      {field('location', 'Location')}
      {field('focus', 'Focus')}
      {form.changed && preview.isError && !asking && (
        <p role="alert">Could not preview these thresholds.</p>
      )}
      {form.changed && shownPreview && (
        <PreviewText
          preview={shownPreview}
          busy={!asking && (settled !== typed || preview.isFetching)}
        />
      )}
      {asking ? (
        <div role="group" aria-label="Confirm the Focus checks">
          {outdated && (
            <p role="alert">
              Not saved: the postings changed since you were asked. This is what saving would do
              now.
            </p>
          )}
          <p>
            Saving sends {postings(checks.length)} to Google for a Focus check.{' '}
            {checksCost(asking.preview.focus_checks_cost)} Evaluating those that pass costs extra.
          </p>
          <div className="actions">
            <button
              type="button"
              disabled={busy}
              aria-busy={busy}
              onClick={() => {
                void saveConfirmed(asking.thresholds, checks).catch(() => {})
              }}
            >
              Save and screen {postings(checks.length)}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setAsking(null)
                setOutdated(false)
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <>
          {outdated && (
            <p role="alert">Not saved: something changed meanwhile. Look again, then save.</p>
          )}
          <div className="actions">
            <button type="submit" disabled={!form.changed || busy} aria-busy={busy}>
              Save
            </button>
            {save.isSuccess && !form.changed && <span className="hint">Saved</span>}
          </div>
        </>
      )}
      {(check.isError || (save.isError && refusal(save.error) === null)) && (
        <p role="alert">Could not save. Try again.</p>
      )}
    </form>
  )
}

/** About what the Focus checks cost, in a sentence. */
function checksCost(cost: number | null): string {
  if (cost === null) return 'What that costs is unknown, as the screening model has no price.'
  if (cost === 0) return 'That costs nothing.'
  const text = costText({ cost, unknown_cost_calls: 0 })
  return text.startsWith('<')
    ? `That costs less than ${text.slice(1)}.`
    : `That costs about ${text}.`
}

/** What saving the thresholds would do to the open postings. */
function PreviewText({ preview, busy }: { preview: ThresholdsPreviewRead; busy: boolean }) {
  const checks = preview.focus_checks.length
  return (
    <div role="status" aria-label="What saving would do" aria-busy={busy}>
      <p>
        {preview.newly_pass} more {preview.newly_pass === 1 ? 'posting passes' : 'postings pass'}{' '}
        title and location. {preview.screen_in} will screen in immediately. {checks}{' '}
        {checks === 1 ? 'needs' : 'need'} a Focus check. {preview.screen_out} will screen out.
      </p>
      {preview.need_description > 0 && (
        <p className="hint">
          {postings(preview.need_description)} would pass title and location, but{' '}
          {preview.need_description === 1 ? 'has' : 'have'} no description yet to check a Focus
          against.
        </p>
      )}
      {preview.focus_checks_waiting > 0 && (
        <p className="hint">
          {postings(preview.focus_checks_waiting)} already{' '}
          {preview.focus_checks_waiting === 1 ? 'waits' : 'wait'} for a Focus check.
        </p>
      )}
      {preview.to_screen > 0 && (
        <p className="hint">
          Not counted: {postings(preview.to_screen)} still to be screened, by the thresholds saved
          by then.
        </p>
      )}
    </div>
  )
}

function postings(count: number): string {
  return `${count} ${count === 1 ? 'posting' : 'postings'}`
}

/** The thresholds for the boards Discovery finds, saved without a preview: they change nothing
 * that is already there. */
export function DiscoveryThresholdsForm({ screening }: { screening: ScreeningRead }) {
  const queryClient = useQueryClient()
  const form = useThresholds(screening.discovery_thresholds)
  const save = useMutation({
    ...saveDiscoveryThresholdsMutation(),
    onSuccess: async () => {
      await queryClient.invalidateQueries()
      form.clear()
    },
  })
  const shipped = screening.models.find((each) => each.model === screening.model)?.discovery

  function field(name: keyof ScreeningRead['discovery_thresholds'], label: string) {
    return (
      <ThresholdField
        label={label}
        value={form.shown(name)}
        shipped={shipped?.[name] ?? screening.discovery_thresholds[name]}
        disabled={save.isPending}
        onChange={(value) => {
          form.type(name, value)
          save.reset()
        }}
      />
    )
  }

  return (
    <form
      aria-label="Discovery filtering"
      onSubmit={(event) => {
        event.preventDefault()
        if (form.changed) save.mutate({ body: { ...form.values, model: screening.model } })
      }}
    >
      <h4>Discovery filtering</h4>
      <p>
        The score at which a board Discovery finds is rejected, as an Aggregator's or as an IT
        Services Firm's. A board is checked once, on its first pull, so new thresholds apply only
        to boards checked from then on. Saving them checks nothing, and leaves your Watchlist, the
        boards already decided and your postings as they are.
      </p>
      {field('aggregator', 'Aggregator')}
      {field('it_services', 'IT Services Firm')}
      <div className="actions">
        <button
          type="submit"
          disabled={!form.changed || save.isPending}
          aria-busy={save.isPending}
        >
          Save
        </button>
        {save.isSuccess && !form.changed && <span className="hint">Saved</span>}
      </div>
      {save.isError && <p role="alert">{refusal(save.error) ?? 'Could not save. Try again.'}</p>}
    </form>
  )
}

/** The model that screens postings and the boards Discovery finds, switched with a button. */
export function ScreeningModelForm({ screening }: { screening: ScreeningRead }) {
  const queryClient = useQueryClient()
  const [model, setModel] = useState(screening.model)
  const change = useMutation({
    ...switchScreeningModelMutation(),
    onSuccess: () => queryClient.invalidateQueries(),
  })
  const other = model !== screening.model

  return (
    <form
      aria-label="Screening model"
      onSubmit={(event) => {
        event.preventDefault()
        if (other) change.mutate({ body: { model } })
      }}
    >
      <label>
        Screening model
        <select
          value={model}
          onChange={(event) => {
            setModel(event.target.value)
            change.reset()
          }}
        >
          {screening.models.map((each) => (
            <option key={each.model} value={each.model}>
              {each.model}
            </option>
          ))}
        </select>
      </label>
      <p className="hint">
        Each model scores differently, so switching puts all five thresholds, here and on Discover,
        back to the new model's defaults and screens every open pulled posting again, which costs calls to Google.
        Boards Discovery has already decided stay as they are.
      </p>
      <div className="actions">
        <button type="submit" disabled={!other || change.isPending} aria-busy={change.isPending}>
          Switch model
        </button>
      </div>
      {change.isError && (
        <p role="alert">{refusal(change.error) ?? 'Could not switch the model. Try again.'}</p>
      )}
    </form>
  )
}
