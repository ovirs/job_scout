/** Says that what shows was loaded before and could not be refreshed since: it is never to pass
 * for current. Gone once a later look succeeds. */
export function Stale({ what }: { what: string }) {
  return (
    <p role="alert">
      Could not refresh {what}, so what shows may be out of date. Trying again by itself.
    </p>
  )
}
