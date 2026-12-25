import { useQuery } from '@tanstack/react-query'
import {
  listSearchedAtssOptions,
  listSearchesOptions,
  listSearchProvidersOptions,
} from './api/@tanstack/react-query.gen'
import type { SearchGroupRead, SearchRead } from './api/types.gen'
import { age } from './age'
import { Badge } from './Badge'
import { CapNotices } from './CapNotices'
import { FREQUENCY_NAMES } from './FrequencyPicker'
import { sectionHref } from './settings/sections'
import { Loading } from './Waiting'

/** The Searches Discovery runs, made from the Screening Rules, with the ATSs it runs them on,
 * how each last ran and what it found. */
export function SearchesPage() {
  const groups = useQuery(listSearchesOptions())
  const searchProviders = useQuery(listSearchProvidersOptions())
  const atss = useQuery(listSearchedAtssOptions())
  const noKey = searchProviders.data?.every((each) => each.key === null) ?? false
  const allOff =
    !noKey &&
    (searchProviders.data?.every((each) => each.key === null || each.frequency === 'off') ??
      false)

  return (
    <section>
      <h2>Searches</h2>
      <p>
        Discovery runs one Search for each Target Title you search for, paired with each search
        word of your Acceptable Locations, on every ATS it searches. They are made from your{' '}
        <a href="#/screening-rules">Screening Rules</a>: change those to change them. Each runs
        as often as the least frequent of its Target Title, the ATS and the Search Provider.
      </p>
      {atss.isSuccess && atss.data.length > 0 && (
        <p>
          ATSs searched:{' '}
          {atss.data
            .map((ats) => `${ats.label} (${FREQUENCY_NAMES[ats.frequency].toLowerCase()})`)
            .join(', ')}
          . A supported ATS is searched every 3 days unless you change it in{' '}
          <a href={sectionHref('discover')}>Settings</a>, where you can also turn on others for Leads.
        </p>
      )}
      {atss.isSuccess && atss.data.length === 0 && (
        <p role="alert">
          Discovery makes no searches: no ATS is searched. A supported ATS is searched once a
          Pipeline supports it, and others once you turn them on in{' '}
          <a href={sectionHref('discover')}>Settings</a>.
        </p>
      )}
      {atss.isError && <p role="alert">Could not load the ATSs searched.</p>}
      {noKey && (
        <p role="alert">
          Discovery makes no searches: no Search Provider has a key. Add one in{' '}
          <a href={sectionHref('accounts')}>Settings</a>.
        </p>
      )}
      {allOff && (
        <p role="alert">
          Discovery makes no searches: every Search Provider with a key is off. Turn one on in{' '}
          <a href={sectionHref('discover')}>Settings</a>.
        </p>
      )}
      {searchProviders.isError && <p role="alert">Could not load the Search Providers.</p>}
      <CapNotices />
      {groups.isPending && <Loading />}
      {groups.isError && <p role="alert">Could not load the Searches.</p>}
      {groups.isSuccess && groups.data.length === 0 && (
        <p>
          No Searches yet. Add a Target Title searched for (not off), and an Acceptable Location
          with search words, to your Screening Rules.
        </p>
      )}
      {groups.isSuccess &&
        groups.data.map((group) => <SearchGroup key={group.target_title} group={group} />)}
    </section>
  )
}

function SearchGroup({ group }: { group: SearchGroupRead }) {
  return (
    <section aria-label={group.target_title}>
      <h3>{group.target_title}</h3>
      <ul className="panel rows">
        {group.searches.map((search) => (
          <SearchItem key={search.id} search={search} />
        ))}
      </ul>
    </section>
  )
}

function SearchItem({ search }: { search: SearchRead }) {
  return (
    <li aria-label={search.location_word}>
      <strong>{search.location_word}</strong>{' '}
      <span className="badges">
        {search.last_run_status === null && <Badge>Never run</Badge>}
        {search.last_run_status === 'ok' && <Badge tone="good">OK</Badge>}
        {search.last_run_status === 'failed' && <Badge tone="bad">Failed</Badge>}
      </span>
      <div className="hint">
        Target Title searched for {FREQUENCY_NAMES[search.frequency].toLowerCase()}
      </div>
      {search.last_run_at !== null && <div className="hint">Last run {age(search.last_run_at)}</div>}
      <div className="hint">
        {count(search.companies_added, 'company', 'companies')} added (
        {search.companies_added_last_7_days} in the last 7 days) ·{' '}
        {count(search.leads_found, 'Lead', 'Leads')} found
      </div>
      {search.last_run_status === 'failed' && search.last_run_error !== null && (
        <p className="hint">{search.last_run_error}</p>
      )}
    </li>
  )
}

/** A count with its noun, singular or plural. */
function count(n: number, one: string, many: string) {
  return `${n} ${n === 1 ? one : many}`
}
