import { useMutation, useQuery } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import {
  listDefaultsOptions,
  listOfferedModelsOptions,
  listProvidersOptions,
  saveDefaultsMutation,
  saveProviderKeyMutation,
} from '../api/@tanstack/react-query.gen'
import type { DefaultsSave, ModelChoiceBody, Provider } from '../api/types.gen'
import { Badge } from '../Badge'
import { ModelChoiceFields, sameChoice, validChoice } from '../ModelChoiceFields'
import { MissingPrice } from '../ModelPrices'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { ChoiceText } from './ChoiceText'
import { KeyForm } from './KeyForm'
import { useDefaultsChanged, useKeyChanged } from './saved'

/** The only screen until the app is set up: first a Provider and its key, then the model every
 * step starts with. */
export function SetupScreen({ hasProvider }: { hasProvider: boolean }) {
  return (
    <main className="setup">
      <h1>
        <span className="brand-mark" aria-hidden="true">
          ◆
        </span>{' '}
        Set up Job Scout
      </h1>
      {hasProvider ? <DefaultsSetup /> : <ProviderSetup />}
    </main>
  )
}

/** One model and effort, saved as the default of every step that has none yet; a step that
 * already has one (its recommended choice, set when its Provider's key was saved) keeps it. */
function DefaultsSetup() {
  const defaultsChanged = useDefaultsChanged()
  const offered = useQuery(listOfferedModelsOptions())
  const defaults = useQuery(listDefaultsOptions())
  const [choice, setChoice] = useState<ModelChoiceBody | null>(null)
  const valid = validChoice(offered.data ?? [], choice)
  const save = useMutation({ ...saveDefaultsMutation(), onSuccess: defaultsChanged })
  const chosen = defaults.data?.filter((entry) => entry.choice) ?? []
  const unchosen = defaults.data?.filter((entry) => !entry.choice) ?? []

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) {
      const body: DefaultsSave = {}
      for (const entry of unchosen) body[entry.step] = valid
      save.mutate({ body })
    }
  }

  return (
    <>
      <h2>Choose a default model</h2>
      {!defaults.isPending && (
        <p>
          {chosen.length > 0
            ? 'The model, and its effort where it has one, for the other steps. The steps listed below keep theirs.'
            : 'The model, and its effort where it has one, that reads, evaluates and writes.'}{' '}
          You can choose another for each step later in Settings: a cheaper one for writing search
          words, say.
        </p>
      )}
      {(offered.isPending || defaults.isPending) && <Loading />}
      {(offered.isError || defaults.isError) && <p role="alert">Could not load the models.</p>}
      {chosen.length > 0 && offered.data && (
        <ul className="rows" aria-label="Already chosen">
          {chosen.map((entry) => (
            <li key={entry.step} aria-label={entry.name}>
              <strong>{entry.name}</strong>{' '}
              {entry.choice && <ChoiceText choice={entry.choice} models={offered.data} />}
              {sameChoice(entry.choice, entry.recommended) && (
                <>
                  {' '}
                  <Badge tone="accent">Recommended</Badge>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {offered.data && !valid && (
        <p className="missing">Your Provider lists no model the app can use.</p>
      )}
      {valid && <MissingPrice choice={valid} />}
      {valid && defaults.data && (
        <form className="panel" onSubmit={submit}>
          <ModelChoiceFields models={offered.data ?? []} value={valid} onChange={setChoice} />
          <div className="actions">
            <button type="submit" disabled={save.isPending} aria-busy={save.isPending}>
              {save.isPending
                ? 'Saving…'
                : chosen.length > 0
                  ? 'Use for the other steps'
                  : 'Use for every step'}
            </button>
          </div>
          {save.isError && (
            <p role="alert">{refusal(save.error) ?? 'Could not save the default. Try again.'}</p>
          )}
        </form>
      )}
    </>
  )
}

/** Pick a Provider and give its key. */
function ProviderSetup() {
  const keyChanged = useKeyChanged()
  const providers = useQuery(listProvidersOptions())
  const save = useMutation({ ...saveProviderKeyMutation(), onSuccess: keyChanged })
  const available = providers.data?.filter((provider) => provider.available) ?? []
  const [chosen, setChosen] = useState<Provider | null>(null)
  const provider = available.find((p) => p.provider === chosen) ?? available[0]

  return (
    <>
      <p>
        Job Scout reads, evaluates and writes with an LLM. Add an API key for a Provider to start;
        you can add more, or change it, later in Settings.
      </p>
      {providers.isPending && <Loading />}
      {providers.isError && <p role="alert">Could not load the Providers.</p>}
      {provider && (
        <div className="panel">
          <label>
            Provider
            <select
              value={provider.provider}
              onChange={(event) => setChosen(event.target.value as Provider)}
            >
              {available.map((p) => (
                <option key={p.provider} value={p.provider}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <KeyForm
            key={provider.provider}
            name={provider.name}
            saveKey={(api_key) =>
              save.mutateAsync({ path: { provider: provider.provider }, body: { api_key } })
            }
          />
        </div>
      )}
    </>
  )
}
