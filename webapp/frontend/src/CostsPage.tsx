import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import {
  getCostsOptions,
  getDiscoveryResultsOptions,
  getLlmUsageOptions,
} from './api/@tanstack/react-query.gen'
import type { CostsRead, FoundRead, SpentRead, TokensUsedRead } from './api/types.gen'
import { day } from './CapNotices'
import { PROVIDER_NAMES } from './ModelChoiceFields'
import { callCount, costText, dollars, spentOfBudget } from './ModelPrices'
import { sectionHref } from './settings/sections'
import { STEP_NAMES } from './steps'
import { Loading } from './Waiting'

/** What the app cost in a calendar month, and why: this month, or a past one the user picks. */
export function CostsPage() {
  // Null for this month, whichever it is when the page is shown
  const [month, setMonth] = useState<string | null>(null)
  const costs = useQuery({
    ...getCostsOptions(month === null ? undefined : { query: { month } }),
    placeholderData: keepPreviousData, // so that the choice of months stays while one loads
  })

  return (
    <section>
      <h2>Costs</h2>
      <p>
        What your LLM calls cost in a calendar month (UTC), and the requests your Search Providers
        used. Every call a Provider answered counts, refused and retried ones included, at its
        model's price when it was made; Decisions calls on Google's free tier count as $0. The
        cost of a call is unknown, not $0, while its model has no price. <a href={sectionHref('models')}>Prices</a>,{' '}
        <a href={sectionHref('accounts')}>Monthly Caps</a> and the{' '}
        <a href={sectionHref('discover')}>First Run Budget</a> are set in Settings.
      </p>
      {costs.data && (
        <label className="inline">
          Month
          <select
            value={month ?? costs.data.month}
            onChange={(event) => setMonth(event.target.value)}
          >
            {costs.data.months.map((each) => (
              <option key={each} value={each}>
                {monthName(each)}
              </option>
            ))}
          </select>
        </label>
      )}
      {(costs.isPending || costs.isPlaceholderData) && <Loading />}
      {costs.isError && (
        <>
          <p role="alert">Could not load the costs.</p>
          <button type="button" disabled={costs.isFetching} onClick={() => void costs.refetch()}>
            Try again
          </button>
        </>
      )}
      {costs.data && !costs.isPlaceholderData && <MonthCosts costs={costs.data} />}
      <DiscoveryResults />
    </section>
  )
}

type Period = 'last_30_days' | 'all_time'

const KIND_NAMES = { fresh: 'Fresh Runs', full: 'Full Sweeps' } as const

/** What Discovery found for its requests, in the last 30 days or all time, whatever the month. */
function DiscoveryResults() {
  const [period, setPeriod] = useState<Period>('last_30_days')
  const results = useQuery(getDiscoveryResultsOptions())

  return (
    <>
      <h3>Discovery results</h3>
      <p>
        What Discovery's searches found for their requests, whatever the month chosen above: the
        companies they added to the Watchlist, and how many of those have at least one posting that
        screened in. A company counts for the Search Run that found it first; one Discovery
        rejected does not count. Frequencies are set in{' '}
        <a href={sectionHref('discover')}>Settings</a>.
      </p>
      <label className="inline">
        Period
        <select value={period} onChange={(event) => setPeriod(event.target.value as Period)}>
          <option value="last_30_days">Last 30 days</option>
          <option value="all_time">All time</option>
        </select>
      </label>
      {results.isPending && <Loading />}
      {results.isError && (
        <>
          <p role="alert">Could not load what Discovery found.</p>
          <button
            type="button"
            disabled={results.isFetching}
            onClick={() => void results.refetch()}
          >
            Try again
          </button>
        </>
      )}
      {results.data &&
        (results.data.kinds.length === 0 ? (
          <p className="hint">Discovery has not searched yet.</p>
        ) : (
          <>
            <FoundTable
              label="Discovery results per ATS"
              heading="ATS"
              period={period}
              rows={results.data.atss.map((each) => ({ key: each.ats, name: each.label, ...each }))}
            />
            <FoundTable
              label="Discovery results per Search Provider"
              heading="Search Provider"
              period={period}
              rows={results.data.search_providers.map((each) => ({
                key: each.search_provider,
                ...each,
              }))}
            />
            <FoundTable
              label="Discovery results per kind of Search Run"
              heading="Search Runs"
              period={period}
              rows={results.data.kinds.map((each) => ({
                key: each.kind,
                name: KIND_NAMES[each.kind],
                ...each,
              }))}
            />
          </>
        ))}
    </>
  )
}

function FoundTable(props: {
  label: string
  heading: string
  period: Period
  rows: (Record<Period, FoundRead> & { key: string; name: string })[]
}) {
  return (
    <CostTable
      label={props.label}
      columns={[props.heading, 'Requests', 'Companies added', 'With a posting screened in']}
    >
      {props.rows.map((row) => {
        const found: FoundRead = row[props.period]
        return (
          <tr key={row.key}>
            <td>{row.name}</td>
            <td>{found.requests.toLocaleString()}</td>
            <td>{found.companies_added.toLocaleString()}</td>
            <td>{found.companies_screened_in.toLocaleString()}</td>
          </tr>
        )
      })}
    </CostTable>
  )
}

/** A month, given by its first day, such as December 2026. */
function monthName(month: string): string {
  return new Date(`${month}T00:00:00Z`).toLocaleDateString('en-GB', {
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
  })
}

function MonthCosts({ costs }: { costs: CostsRead }) {
  const name = monthName(costs.month)
  const isThisMonth = costs.month === costs.months[0]
  return (
    <>
      <h3>LLM Providers</h3>
      <p>
        At its Monthly Cap, automatic work on a Provider waits until the next month. Every call
        counts toward it but those of First Runs.
        {!isThisMonth && ' The caps are those set now, which may not be those of then.'}
      </p>
      {costs.providers.length === 0 ? (
        <p className="hint">No LLM calls in {name}.</p>
      ) : (
        <CostTable
          label="Cost per LLM Provider"
          columns={[
            'Provider',
            'Calls',
            'Cost',
            'Toward its Monthly Cap',
            isThisMonth ? 'Monthly Cap' : 'Monthly Cap now',
          ]}
        >
          {costs.providers.map((each) => (
            <tr key={each.provider}>
              <td>{PROVIDER_NAMES[each.provider]}</td>
              <td>{each.calls.toLocaleString()}</td>
              <td>{costText(each)}</td>
              <td>{costText(each.toward_cap)}</td>
              <td>{each.monthly_cap === null ? 'Off' : dollars(each.monthly_cap, 2)}</td>
            </tr>
          ))}
          <tr>
            <th scope="row">Total</th>
            <td>{costs.total.calls.toLocaleString()}</td>
            <td>{costText(costs.total)}</td>
            <td />
            <td />
          </tr>
        </CostTable>
      )}

      <h3>Steps</h3>
      <p>
        Automatic work is what the app starts by itself, First Runs included; the rest you started
        yourself.
      </p>
      {costs.steps.length === 0 ? (
        <p className="hint">No LLM calls in {name}.</p>
      ) : (
        <CostTable label="Cost per step" columns={['Step', 'Automatic', 'Started by you']}>
          {costs.steps.map((each) => (
            <tr key={each.step}>
              <td>{STEP_NAMES[each.step]}</td>
              <td>{costOfCalls(each.automatic)}</td>
              <td>{costOfCalls(each.user_started)}</td>
            </tr>
          ))}
        </CostTable>
      )}

      {isThisMonth && <TokensUsed />}

      <h3>Evaluations by day</h3>
      {costs.evaluation_days.length === 0 ? (
        <p className="hint">No Evaluations in {name}.</p>
      ) : (
        <CostTable label="Evaluation cost per day" columns={['Day (UTC)', 'Calls', 'Cost']}>
          {costs.evaluation_days.map((each) => (
            <tr key={each.day}>
              <td>{day(each.day)}</td>
              <td>{each.calls.toLocaleString()}</td>
              <td>{costText(each)}</td>
            </tr>
          ))}
        </CostTable>
      )}

      <h3>First Runs</h3>
      <p>
        What the automatic work on the postings an ATS's First Run brought in cost. It is part of
        the costs above, and may go on over several months. It draws on the First Run Budget, one
        amount for all First Runs, whatever the month, and not on the Monthly Caps.
      </p>
      <p>Spent of the First Run Budget: {spentOfBudget(costs.first_run_budget)}.</p>
      {costs.first_run_budget.reached && (
        <p role="alert">
          First Runs used up the First Run Budget: their work waits until you raise it in{' '}
          <a href={sectionHref('discover')}>Settings</a>.
        </p>
      )}
      {costs.first_runs.length === 0 ? (
        <p className="hint">No First Run has cost anything yet.</p>
      ) : (
        <CostTable label="First Run cost per ATS" columns={['ATS', name, 'In all']}>
          {costs.first_runs.map((each) => (
            <tr key={each.ats}>
              <td>{each.label}</td>
              <td>{costOfCalls(each.month)}</td>
              <td>{costOfCalls(each.in_all)}</td>
            </tr>
          ))}
        </CostTable>
      )}

      <h3>Search Providers</h3>
      {!isThisMonth && (
        <p className="hint">The Monthly Caps are those set now, which may not be those of then.</p>
      )}
      <CostTable
        label="Requests per Search Provider"
        columns={['Search Provider', 'Requests', isThisMonth ? 'Monthly Cap' : 'Monthly Cap now']}
      >
        {costs.search_providers.map((each) => (
          <tr key={each.search_provider}>
            <td>{each.name}</td>
            <td>
              {each.requests.toLocaleString()}
              {each.held > 0 && ` + ${each.held.toLocaleString()} held by runs not reported`}
            </td>
            <td>{each.monthly_cap === null ? 'Off' : each.monthly_cap.toLocaleString()}</td>
          </tr>
        ))}
      </CostTable>
    </>
  )
}

/** The tokens this month's calls used. The API counts them for the current month only. */
function TokensUsed() {
  const usage = useQuery(getLlmUsageOptions())

  return (
    <>
      <h3>Tokens</h3>
      <p>
        The tokens your LLM calls used this month, per Provider, model and step. Cached input is
        counted apart, as it costs less.
      </p>
      {usage.isPending && <Loading />}
      {usage.isError && <p role="alert">Could not load this month's tokens.</p>}
      {usage.data &&
        (usage.data.tokens.length === 0 ? (
          <p className="hint">No LLM calls yet this month.</p>
        ) : (
          <CostTable
            label="Tokens used this month"
            columns={[
              'Provider',
              'Model',
              'Step',
              'Calls',
              'Input',
              'Cache read',
              'Cache write',
              'Output',
              'Cost',
            ]}
          >
            {usage.data.tokens.map((row) => (
              <TokensRow key={`${row.provider} ${row.model} ${row.step}`} row={row} />
            ))}
          </CostTable>
        ))}
    </>
  )
}

function TokensRow({ row }: { row: TokensUsedRead }) {
  const count = (value: number | null) => (value === null ? '–' : value.toLocaleString())
  return (
    <tr>
      <td>{PROVIDER_NAMES[row.provider]}</td>
      <td>{row.model}</td>
      <td>{STEP_NAMES[row.step]}</td>
      <td>{count(row.calls)}</td>
      <td>{count(row.input_tokens)}</td>
      <td>{count(row.cache_read_tokens)}</td>
      <td>{count(row.cache_write_tokens)}</td>
      <td>{count(row.output_tokens)}</td>
      <td>{costText(row)}</td>
    </tr>
  )
}

/** What the calls cost and how many there were, or a dash for none. */
function costOfCalls(spent: SpentRead): string {
  if (spent.calls === 0) return '–'
  return `${costText(spent)} (${callCount(spent)})`
}

function CostTable(props: { label: string; columns: string[]; children: ReactNode }) {
  return (
    <table aria-label={props.label}>
      <thead>
        <tr>
          {props.columns.map((column) => (
            <th key={column} scope="col">
              {column}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>{props.children}</tbody>
    </table>
  )
}
