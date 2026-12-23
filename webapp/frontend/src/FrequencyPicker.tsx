import type { Frequency } from './api/types.gen'

/** How often Discovery searches, as the user reads it, in the order they are offered. */
export const FREQUENCY_NAMES: Record<Frequency, string> = {
  off: 'Off',
  weekly: 'Weekly',
  every_3_days: 'Every 3 days',
  daily: 'Daily',
}

/** A choice of how often Discovery searches, saved as soon as it is changed: `saving` while the
 * change is on its way, `saved` once it is, `failed` with the reason if it was not. */
export function FrequencyPicker(props: {
  label: string
  value: Frequency
  onChange: (frequency: Frequency) => void
  saving?: boolean
  saved?: boolean
  failed?: string | null
  disabled?: boolean
}) {
  return <SettingPicker {...props} names={FREQUENCY_NAMES} />
}

/** A choice of one of `names`, offered in their order, saved as soon as it is changed:
 * `saving` while the change is on its way, `saved` once it is, `failed` with the reason if it
 * was not. */
export function SettingPicker<T extends string>({
  label,
  names,
  value,
  onChange,
  saving = false,
  saved = false,
  failed = null,
  disabled = false,
}: {
  label: string
  names: Record<T, string>
  value: T
  onChange: (value: T) => void
  saving?: boolean
  saved?: boolean
  failed?: string | null
  disabled?: boolean
}) {
  return (
    <div className="actions">
      <label>
        {label}
        <select
          value={value}
          disabled={disabled || saving}
          aria-busy={saving}
          onChange={(event) => onChange(event.target.value as T)}
        >
          {(Object.keys(names) as T[]).map((each) => (
            <option key={each} value={each}>
              {names[each]}
            </option>
          ))}
        </select>
      </label>
      {saved && !saving && <span className="hint">Saved</span>}
      {failed !== null && <p role="alert">{failed}</p>}
    </div>
  )
}

/** A choice of one of `names` that is not saved until the user says: changed, it shows the
 * change as not saved yet, with Save and Discard, so that its effect can be weighed first.
 * `draft` is the change, undefined while there is none; `onDraft` sets or drops it. */
export function DraftPicker<T extends string>({
  label,
  names,
  saved,
  draft,
  onDraft,
  onSave,
  saving = false,
  justSaved = false,
  failed = null,
}: {
  label: string
  names: Record<T, string>
  saved: T
  draft: T | undefined
  onDraft: (value: T | undefined) => void
  onSave: (value: T) => void
  saving?: boolean
  justSaved?: boolean
  failed?: string | null
}) {
  const changed = draft !== undefined && draft !== saved
  return (
    <div className="actions">
      <label>
        {label}
        <select
          value={draft ?? saved}
          disabled={saving}
          aria-busy={saving}
          onChange={(event) => {
            const value = event.target.value as T
            onDraft(value === saved ? undefined : value)
          }}
        >
          {(Object.keys(names) as T[]).map((each) => (
            <option key={each} value={each}>
              {names[each]}
            </option>
          ))}
        </select>
      </label>
      {changed && (
        <>
          <span className="hint">Not saved</span>
          <button
            type="button"
            aria-label={`Save ${label}`}
            onClick={() => onSave(draft)}
            disabled={saving}
            aria-busy={saving}
          >
            Save
          </button>
          <button
            type="button"
            aria-label={`Discard ${label}`}
            onClick={() => onDraft(undefined)}
            disabled={saving}
          >
            Discard
          </button>
        </>
      )}
      {!changed && justSaved && !saving && <span className="hint">Saved</span>}
      {failed !== null && <p role="alert">{failed}</p>}
    </div>
  )
}
