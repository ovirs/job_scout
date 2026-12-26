import { type InvalidateOptions, useQueryClient } from '@tanstack/react-query'

/** Reads everything the Watchlist page shows again. */
export function useRefresh() {
  const queryClient = useQueryClient()
  return (options?: InvalidateOptions) =>
    Promise.all(
      ['listWatchlist', 'getWatchlistCompany', 'listCompanyPostings'].map((_id) =>
        queryClient.invalidateQueries({ queryKey: [{ _id }] }, options),
      ),
    )
}
