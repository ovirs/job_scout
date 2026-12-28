import type { QueryClient } from '@tanstack/react-query'
import { getJobPostingQueryKey, listJobPostingsQueryKey } from './api/@tanstack/react-query.gen'
import type { JobPostingDetailRead } from './api/types.gen'

/** Show a posting as the action the user took on it returned it. A look at it already under way
 * may have read it before, so it is given up on rather than let undo what shows. */
export async function showChanged(queryClient: QueryClient, changed: JobPostingDetailRead) {
  const queryKey = getJobPostingQueryKey({ path: { job_posting_id: changed.id } })
  await queryClient.cancelQueries({ queryKey })
  queryClient.setQueryData(queryKey, changed)
  await queryClient.invalidateQueries({ queryKey: listJobPostingsQueryKey() })
}
