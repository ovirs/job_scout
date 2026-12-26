import { useMutation, useQueryClient } from '@tanstack/react-query'
import { tryWaitAgainMutation } from './api/@tanstack/react-query.gen'
import type { WaitRead } from './api/types.gen'
import { refusal } from './refusal'

/** Makes a call at once to a Provider that refused the user's account, rather than at the next
 * time it is tried by itself. */
export function TryAgain({ wait }: { wait: WaitRead }) {
  const queryClient = useQueryClient()
  const tryAgain = useMutation({
    ...tryWaitAgainMutation(),
    // Whatever waited may be under way again, on any page
    onSettled: () => queryClient.invalidateQueries(),
  })
  return (
    <>
      <button
        type="button"
        disabled={tryAgain.isPending}
        aria-busy={tryAgain.isPending}
        onClick={() => tryAgain.mutate({ path: { wait_id: wait.id } })}
      >
        {tryAgain.isPending ? 'Trying…' : 'Try again'}
      </button>
      {tryAgain.isError && (
        <p role="alert">{refusal(tryAgain.error) ?? 'Could not try again. Try once more.'}</p>
      )}
    </>
  )
}
