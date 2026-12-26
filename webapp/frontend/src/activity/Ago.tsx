import { dayAndClock, lasted, secondsBetween } from './words'

/** How long before the page's time that was; the time itself on hover. */
export function Ago({ asOf, time }: { asOf: string; time: string }) {
  return (
    <time dateTime={time} title={dayAndClock(time)}>
      {secondsBetween(time, asOf) < 1 ? 'just now' : `${lasted(asOf, time)} ago`}
    </time>
  )
}
