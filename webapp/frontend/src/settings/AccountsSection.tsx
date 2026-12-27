import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, type ReactNode, useState } from 'react'
import { age } from '../age'
import {
  listProvidersOptions,
  listSearchProvidersOptions,
  listSearchRequestsOptions,
  removeProviderKeyMutation,
  removeSearchProviderKeyMutation,
  saveProviderKeyMutation,
  saveProviderMonthlyCapMutation,
  saveProviderPaidTierMutation,
  saveSearchProviderKeyMutation,
  saveSearchProviderMonthlyCapMutation,
} from '../api/@tanstack/react-query.gen'
import type {
  Provider,
  ProviderKeyRead,
  ProviderRead,
  SearchProvider,
  SearchProviderRead,
  SearchRequestsRead,
} from '../api/types.gen'
import { Badge } from '../Badge'
import { callCount, costText, dollars } from '../ModelPrices'
import { refusal } from '../refusal'
import { Loading } from '../Waiting'
import { KeyForm } from './KeyForm'
import { DollarLimitForm } from './limits'
import { Help, Meter } from './pieces'
import { type Problem, ProblemNotice } from './problems'
import { useDiscoverySaved, useKeyChanged, usePaidTierSaved } from './saved'

/** What each company is for. */
const USES: Record<Provider | SearchProvider, string> = {
  anthropic: 'Claude models',
  openai: 'GPT models',
  google: 'Gemini models, and all Screening',
  serper: 'Google results. Start with this one',
  brave: 'Its own index. Finds some companies Serper misses',
}

/** Each company the app calls with a key of the user's: its key, its Monthly Cap and what it
 * used this month, with what is wrong with it. */
export function AccountsSection({ problems }: { problems: Problem[] }) {
  const providers = useQuery(listProvidersOptions())
  const searchProviders = useQuery(listSearchProvidersOptions())
  const usage = useQuery(listSearchRequestsOptions())
  const about = (company: Provider | SearchProvider) =>
    problems.filter((each) => each.account === company)

  return (
    <>
      <h3>Accounts</h3>
      <p className="hint">
        Each company the app calls, with your API key for it, its Monthly Cap and what it used of
        it. Once a cap is reached, automatic work on that company waits until the next calendar
        month (UTC), or until you raise the cap.
      </p>
      {problems
        .filter((each) => each.fix === 'accounts' && each.account === undefined)
        .map((each) => (
          <ProblemNotice key={each.id} problem={each} at="accounts" />
        ))}

      <section>
        <h4>LLM Providers</h4>
        <p className="hint">Screen, read, evaluate and write. You need at least one.</p>
        {providers.isPending && <Loading />}
        {providers.isError && <p role="alert">Could not load the Providers.</p>}
        {providers.data && (
          <ul className="accounts" aria-label="LLM Providers">
            {providers.data.map((each) => (
              <ProviderItem
                key={each.provider}
                provider={each}
                problems={about(each.provider)}
              />
            ))}
          </ul>
        )}
        <Help label="How these Monthly Caps work">
          <p>
            A Provider's cap is in dollars, $25 unless you choose otherwise or turn it off. Calls
            under way when it is reached finish, so the month may end slightly past it. Work you
            start yourself always runs, and counts. First Runs do not count, and go on: they draw
            on the First Run Budget, on Discover.
          </p>
        </Help>
      </section>

      <section>
        <h4>Search Providers</h4>
        <p className="hint">Find companies for Discover. Without one, it does not search.</p>
        {searchProviders.isPending && <Loading />}
        {searchProviders.isError && <p role="alert">Could not load the Search Providers.</p>}
        {usage.isError && <p role="alert">Could not load this month's search requests.</p>}
        {searchProviders.data && (
          <ul className="accounts" aria-label="Search Providers">
            {searchProviders.data.map((each) => (
              <SearchProviderItem
                key={each.search_provider}
                searchProvider={each}
                problems={about(each.search_provider)}
              />
            ))}
          </ul>
        )}
        <Help label="How these Monthly Caps work">
          <p>
            A Search Provider's cap is in requests, 2,000 on Serper and 900 on Brave unless you
            choose otherwise or turn it off. A run is started only while its pages fit in what is
            left of the month; once they do not, its Search Runs wait until the next month, while
            the other Search Provider goes on. Key checks count too.
          </p>
        </Help>
      </section>

      <Help label="What happens to your keys">
        <p>
          A key is checked with its company before it is saved, and is never shown in full again.
          On a Search Provider, the check is one search, which counts as use on your plan.
        </p>
      </Help>
    </>
  )
}

function ProviderItem({ provider, problems }: { provider: ProviderRead; problems: Problem[] }) {
  const keyChanged = useKeyChanged()
  const save = useMutation({ ...saveProviderKeyMutation(), onSuccess: keyChanged })
  const remove = useMutation({ ...removeProviderKeyMutation(), onSuccess: keyChanged })
  const path = { provider: provider.provider }

  if (!provider.available) {
    return (
      <li aria-label={provider.name}>
        <div>
          <strong>{provider.name}</strong> <Badge>Not available yet</Badge>
        </div>
      </li>
    )
  }

  return (
    <AccountItem
      name={provider.name}
      use={USES[provider.provider]}
      storedKey={provider.key}
      saveKey={(api_key) => save.mutateAsync({ path, body: { api_key } })}
      removeKey={() => remove.mutateAsync({ path })}
      removing="If it is your only Provider, the app returns to the setup screen."
      cap={<ProviderCapForm provider={provider} />}
      problems={problems}
      note={
        provider.provider === 'google' && (
          <>
            {provider.paid_tier !== null && <PaidTier saved={provider.paid_tier} />}
            <GoogleScreeningNote />
          </>
        )
      }
    />
  )
}

function SearchProviderItem({
  searchProvider,
  problems,
}: {
  searchProvider: SearchProviderRead
  problems: Problem[]
}) {
  const keyChanged = useDiscoverySaved()
  // A refused key's check counts toward this month's requests too
  const save = useMutation({ ...saveSearchProviderKeyMutation(), onSettled: keyChanged })
  const remove = useMutation({ ...removeSearchProviderKeyMutation(), onSuccess: keyChanged })
  const path = { search_provider: searchProvider.search_provider }

  return (
    <AccountItem
      name={searchProvider.name}
      use={USES[searchProvider.search_provider]}
      storedKey={searchProvider.key}
      saveKey={(api_key) => save.mutateAsync({ path, body: { api_key } })}
      removeKey={() => remove.mutateAsync({ path })}
      removing="Discovery stops searching with it. With no key left, it makes no searches."
      cap={<MonthlyCapForm searchProvider={searchProvider} onSaved={keyChanged} />}
      problems={problems}
    />
  )
}

/** One company's row: its key, masked, to replace or remove, or the form to add one, beside its
 * Monthly Cap, over what is wrong with it. `removing` warns what removing the key does. */
function AccountItem({
  name,
  use,
  storedKey,
  saveKey,
  removeKey,
  removing,
  cap,
  problems,
  note,
}: {
  name: string
  use: string
  storedKey: ProviderKeyRead | null
  saveKey: (apiKey: string) => Promise<unknown>
  removeKey: () => Promise<unknown>
  removing: string
  cap: ReactNode
  problems: Problem[]
  note?: ReactNode
}) {
  const [replacing, setReplacing] = useState(false)
  const remove = useMutation({ mutationFn: removeKey })

  function confirmRemove() {
    if (window.confirm(`Remove your ${name} key?\n\n${removing}`)) remove.mutate()
  }

  return (
    <li aria-label={name}>
      <div>
        <strong>{name}</strong>
        <p className="hint">{use}</p>
      </div>
      <div>
        {storedKey ? (
          <p>
            <code>{storedKey.masked}</code>, saved {age(storedKey.saved_at)}
          </p>
        ) : (
          <p className="missing">No key</p>
        )}
        {storedKey && !replacing && (
          <div className="actions">
            <button type="button" onClick={() => setReplacing(true)}>
              Replace key
            </button>
            <button
              type="button"
              onClick={confirmRemove}
              disabled={remove.isPending}
              aria-busy={remove.isPending}
            >
              Remove key
            </button>
          </div>
        )}
        {(!storedKey || replacing) && (
          <KeyForm
            name={name}
            saveKey={saveKey}
            onSaved={() => setReplacing(false)}
            onCancel={storedKey ? () => setReplacing(false) : undefined}
          />
        )}
        {remove.isError && <p role="alert">Could not remove the key. Try again.</p>}
      </div>
      <div>{cap}</div>
      {(problems.length > 0 || note) && (
        <div className="account-notes">
          {problems.map((each) => (
            <ProblemNotice key={each.id} problem={each} at="accounts" />
          ))}
          {note}
        </div>
      )}
    </li>
  )
}

/** Whether the Google key is on Google's paid tier, `saved` as it is ticked. */
function PaidTier({ saved }: { saved: boolean }) {
  const { onSuccess, onSettled } = usePaidTierSaved()
  const save = useMutation({ ...saveProviderPaidTierMutation(), onSuccess, onSettled })
  return (
    <div role="group" aria-label="Google's paid tier">
      <label className="check">
        <input
          type="checkbox"
          aria-describedby="paid-tier-help"
          // While it is being saved, as it was ticked; if that fails, as it is saved
          checked={save.isPending ? save.variables.body.paid_tier : saved}
          disabled={save.isPending}
          onChange={(event) =>
            save.mutate({
              path: { provider: 'google' },
              body: { paid_tier: event.target.checked },
            })
          }
        />
        This key is on Google's paid tier
      </label>
      <p className="hint" id="paid-tier-help">
        Ticked, Screening and Discovery's board checks run faster, and their cost counts at the
        model's price. Unticked, they keep to the free tier's limits and count as $0. This does not
        change your plan with Google: ticked on a free key, Google refuses calls over its limits
        and work is delayed.
      </p>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not save the tier. Try again.'}</p>
      )}
    </div>
  )
}

/** What Screening sends Google. */
function GoogleScreeningNote() {
  return (
    <Help label="What Screening sends Google">
      <p>
        Screening runs on this key: it sends Google each pulled posting and your Screening Rules,
        never your Career Profile, Preferences, Deal Breakers or Writing Guide. On Google's free
        tier, Google may use what is sent to improve its products, and people may review it. See
        Screening in the README.
      </p>
    </Help>
  )
}

/** What a Provider's calls cost this month toward its Monthly Cap. */
function SpentThisMonth({ provider }: { provider: ProviderRead }) {
  const { monthly_cap: cap, toward_cap: spent } = provider
  return (
    <div className="hint">
      This month: {costText(spent)}
      {cap === null ? ', with no Monthly Cap' : ` of its Monthly Cap of ${dollars(cap, 2)}`}, for{' '}
      {callCount(spent)}, First Runs left out.
      {spent.unknown_cost_calls > 0 &&
        ' A call whose cost is unknown counts once its model has a price.'}
      <Meter used={spent.cost ?? 0} limit={cap} />
    </div>
  )
}

/** This month's requests through a Search Provider, against its Monthly Cap. */
function UsedThisMonth({ usage }: { usage: SearchRequestsRead }) {
  const held = usage.held > 0 ? `, and ${usage.held} held by runs not reported yet` : ''
  return (
    <div className="hint">
      This month: {usage.requests} requests used{held}
      {usage.monthly_cap === null
        ? ', with no Monthly Cap'
        : ` of its Monthly Cap of ${usage.monthly_cap}, ${usage.left} left`}
      .
      <Meter used={usage.requests + usage.held} limit={usage.monthly_cap} />
    </div>
  )
}

/** A Provider's Monthly Cap in dollars, or none, saved with its button, with what it cost this
 * month. */
function ProviderCapForm({ provider }: { provider: ProviderRead }) {
  const queryClient = useQueryClient()
  const save = useMutation({
    ...saveProviderMonthlyCapMutation(),
    // The work an earlier cap held may resume, on any page
    onSuccess: () => queryClient.invalidateQueries(),
  })
  return (
    <DollarLimitForm
      name={`Monthly Cap on ${provider.name}`}
      amountLabel="Dollars a month"
      noun="cap"
      saved={provider.monthly_cap}
      save={save}
      onSave={(monthly_cap) =>
        save.mutate({ path: { provider: provider.provider }, body: { monthly_cap } })
      }
    >
      <SpentThisMonth provider={provider} />
    </DollarLimitForm>
  )
}

/** A Search Provider's Monthly Cap in requests, or none, saved with its button, with this
 * month's requests. */
function MonthlyCapForm({
  searchProvider,
  onSaved,
}: {
  searchProvider: SearchProviderRead
  onSaved: () => void
}) {
  const usage = useQuery(listSearchRequestsOptions())
  const saved = searchProvider.monthly_cap
  const [capped, setCapped] = useState(saved !== null)
  const [count, setCount] = useState(String(saved ?? ''))
  const save = useMutation({ ...saveSearchProviderMonthlyCapMutation(), onSuccess: onSaved })
  const name = searchProvider.name
  const cap = Number(count)
  const valid = !capped || (count.trim() !== '' && Number.isInteger(cap) && cap >= 1)
  const mine = usage.data?.find((each) => each.search_provider === searchProvider.search_provider)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (valid) {
      save.mutate({
        path: { search_provider: searchProvider.search_provider },
        body: { monthly_cap: capped ? cap : null },
      })
    }
  }

  return (
    <form onSubmit={submit} aria-label={`Monthly Cap on ${name}`}>
      {mine && <UsedThisMonth usage={mine} />}
      <label className="check">
        <input
          type="checkbox"
          checked={capped}
          onChange={(event) => {
            setCapped(event.target.checked)
            save.reset()
          }}
        />
        Monthly Cap on {name}
      </label>
      <label>
        Requests a month
        <input
          type="number"
          min={1}
          step={1}
          required={capped}
          disabled={!capped}
          value={count}
          onChange={(event) => {
            setCount(event.target.value)
            save.reset()
          }}
        />
      </label>
      <div className="actions">
        <button type="submit" disabled={!valid || save.isPending} aria-busy={save.isPending}>
          Save cap
        </button>
        {save.isSuccess && <span className="hint">Saved</span>}
      </div>
      {save.isError && (
        <p role="alert">{refusal(save.error) ?? 'Could not save the cap. Try again.'}</p>
      )}
    </form>
  )
}
