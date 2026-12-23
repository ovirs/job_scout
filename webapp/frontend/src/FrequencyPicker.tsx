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
export function FrequencyPicker({
  label,
  value,
  onChange,
  saving = false,
  saved = false,
  failed = null,
  disabled = false,
}: {
  label: string
  value: Frequency
  onChange: (frequency: Frequency) => void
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
          onChange={(event) => onChange(event.target.value as Frequency)}
        >
          {(Object.keys(FREQUENCY_NAMES) as Frequency[]).map((frequency) => (
            <option key={frequency} value={frequency}>
              {FREQUENCY_NAMES[frequency]}
            </option>
          ))}
        </select>
      </label>
      {saved && !saving && <span className="hint">Saved</span>}
      {failed !== null && <p role="alert">{failed}</p>}
    </div>
  )
}
