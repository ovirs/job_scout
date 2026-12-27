import { useMutation, useQuery } from '@tanstack/react-query'
import {
  getStageSwitchesOptions,
  saveStageSwitchMutation,
} from '../api/@tanstack/react-query.gen'
import type { SwitchedStage } from '../api/types.gen'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { Field } from './pieces'
import { useStageSwitched } from './saved'

/** What each switch turns on and off, and what still runs while it is off. */
const ABOUT: Record<SwitchedStage, { does: string; off: string }> = {
  screening: {
    does: 'Automatically screen pulled postings',
    off:
      'Off pauses it: pulled postings wait unscreened, and only those already screened in go on. ' +
      'Discovery still checks the boards it finds.',
  },
  extraction: {
    does: 'Automatically read postings that screened in',
    off:
      'Off pauses it, and automatic Evaluation with it: postings that screened in wait for both. ' +
      'A Clipping you paste is still read, and evaluated.',
  },
  evaluation: {
    does: 'Automatically evaluate postings',
    off: 'Off pauses it: postings wait to be evaluated. One you evaluate yourself still is.',
  },
}

/** A stage's automatic work on or off, saved as it is switched. */
export function StageSwitch({ stage }: { stage: SwitchedStage }) {
  const { does, off } = ABOUT[stage]
  return (
    <Field label="Automatic work" say="Takes effect at once">
      <Switch stage={stage} does={does} />
      <p className="hint">{off} Once it is on again, everything that waited goes on.</p>
    </Field>
  )
}

function Switch({ stage, does }: { stage: SwitchedStage; does: string }) {
  const switches = useQuery(getStageSwitchesOptions())
  const save = useMutation({ ...saveStageSwitchMutation(), onSuccess: useStageSwitched() })
  if (switches.isError) return <p role="alert">Could not load whether it is on.</p>
  if (switches.isPending) return <Loading />
  return (
    <>
      <label className="check">
        <input
          type="checkbox"
          role="switch"
          // While it is being saved, as it was switched
          checked={save.isPending ? save.variables.body.on : switches.data[stage]}
          disabled={save.isPending}
          onChange={(event) =>
            save.mutate({ path: { stage }, body: { on: event.target.checked } })
          }
        />
        {does}
      </label>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not switch it. Try again.'}</p>
      )}
    </>
  )
}
