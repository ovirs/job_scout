import { useQueryClient } from '@tanstack/react-query'

/** Reads everything the Watchlist page shows again. */
export function useRefresh() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all(
      ['listWatchlist', 'getWatchlistCompany', 'listCompanyPostings'].map((_id) =>
        queryClient.invalidateQueries({ queryKey: [{ _id }] }),
      ),
    )
}
