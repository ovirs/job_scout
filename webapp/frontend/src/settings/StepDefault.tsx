import { useMutation, useQuery } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  listDefaultsOptions,
  listOfferedModelsOptions,
  saveDefaultsMutation,
} from '../api/@tanstack/react-query.gen'
import type { DefaultRead, ModelChoiceBody, OfferedModelRead, Step } from '../api/types.gen'
import { Badge } from '../Badge'
import { ModelChoiceFields, sameChoice, validChoice } from '../ModelChoiceFields'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { ChoiceText } from './ChoiceText'
import { useDefaultsChanged } from './saved'
import { sectionHref } from './sections'

/** The model a step runs with unless another is picked for the run, and its effort where the
 * model has one, saved with its button. */
export function StepDefault({ step }: { step: Step }) {
  const defaults = useQuery(listDefaultsOptions())
  const offered = useQuery(listOfferedModelsOptions())
  const entry = defaults.data?.find((each) => each.step === step)

  if (defaults.isError || offered.isError)
    return <p role="alert">Could not load the default model.</p>
  if (!entry || !offered.data) return <Loading />
  return <DefaultForm entry={entry} models={offered.data} />
}

function DefaultForm({ entry, models }: { entry: DefaultRead; models: OfferedModelRead[] }) {
  const defaultsChanged = useDefaultsChanged()
  // Without a default yet, the picker starts at the step's recommended choice
  const [choice, setChoice] = useState<ModelChoiceBody | null>(entry.choice ?? entry.recommended)
  const valid = validChoice(models, choice)
  const save = useMutation({ ...saveDefaultsMutation(), onSuccess: defaultsChanged })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) save.mutate({ body: { [entry.step]: valid } })
  }

  return (
    <>
      {entry.choice ? (
        <p>
          <ChoiceText choice={entry.choice} models={models} />
          {sameChoice(entry.choice, entry.recommended) && (
            <>
              {' '}
              <Badge tone="accent">Recommended</Badge>
            </>
          )}
        </p>
      ) : (
        <p className="missing">None chosen</p>
      )}
      {entry.recommended && !sameChoice(entry.choice, entry.recommended) && (
        <p className="hint">
          Recommended: <ChoiceText choice={entry.recommended} models={models} />
        </p>
      )}
      {valid ? (
        <form onSubmit={submit} aria-label={entry.name}>
          <ModelChoiceFields models={models} value={valid} onChange={setChoice} />
          <div className="actions">
            <button type="submit" disabled={save.isPending} aria-busy={save.isPending}>
              Save
            </button>
          </div>
          {save.isError && (
            <p role="alert">{refusal(save.error) ?? 'Could not save the default. Try again.'}</p>
          )}
        </form>
      ) : (
        <p className="missing">
          No models are offered: add a Provider's key in <a href={sectionHref('accounts')}>Accounts</a>
          , or offer one again in <a href={sectionHref('models')}>Models and prices</a>.
        </p>
      )}
    </>
  )
}
