import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { getCostsOptions } from './api/@tanstack/react-query.gen'
import type { CostsRead, SpentRead } from './api/types.gen'
import { day } from './CapNotices'
import { PROVIDER_NAMES } from './ModelChoiceFields'
import { costText } from './ModelPrices'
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
        model's price when it was made. The cost of a call is unknown, not $0, while its model has
        no price. Prices and Monthly Caps are set in <a href="#/settings">Settings</a>.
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
    </section>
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
      {costs.providers.length === 0 ? (
        <p className="hint">No LLM calls in {name}.</p>
      ) : (
        <CostTable label="Cost per LLM Provider" columns={['Provider', 'Calls', 'Cost']}>
          {costs.providers.map((each) => (
            <tr key={each.provider}>
              <td>{PROVIDER_NAMES[each.provider]}</td>
              <td>{each.calls.toLocaleString()}</td>
              <td>{costText(each)}</td>
            </tr>
          ))}
          <tr>
            <th scope="row">Total</th>
            <td>{costs.total.calls.toLocaleString()}</td>
            <td>{costText(costs.total)}</td>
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
        the costs above, and may go on over several months.
      </p>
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

/** What the calls cost and how many there were, or a dash for none. */
function costOfCalls(spent: SpentRead): string {
  if (spent.calls === 0) return '–'
  return `${costText(spent)} (${spent.calls.toLocaleString()} ${spent.calls === 1 ? 'call' : 'calls'})`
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
