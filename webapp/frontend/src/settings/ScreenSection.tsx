import { useQuery } from '@tanstack/react-query'
import { getScreeningOptions } from '../api/@tanstack/react-query.gen'
import type { ScreeningRead } from '../api/types.gen'
import { Loading } from '../Waiting'
import { Advanced, Field } from './pieces'
import { PostingThresholdsForm, ScreeningModelForm } from './ScreeningTuning'
import { sectionHref } from './sections'
import { StageSwitch } from './StageSwitch'

/** Screening: the model it runs on, the open postings waiting to be screened, and the scores a
 * posting must reach. */
export function ScreenSection() {
  const screening = useQuery(getScreeningOptions())

  return (
    <>
      <h3>Screen</h3>
      <p className="hint">
        Every open posting pulled from a board is screened against your Screening Rules on Google's
        Gemini Decisions API, with your Google key, and again when your Screening Rules change.
      </p>
      <StageSwitch stage="screening" />
      <Field label="What must match" say="Target Titles, Focuses and Acceptable Locations">
        <a href="#/screening-rules">Screening Rules</a>
      </Field>
      {screening.isPending && <Loading />}
      {screening.isError && <p role="alert">Could not load Screening.</p>}
      {screening.data && <ScreeningFields screening={screening.data} />}
    </>
  )
}

function ScreeningFields({ screening }: { screening: ScreeningRead }) {
  // The forms start over with a model switched to, whose thresholds are its own
  return (
    <>
      <Field label="Model" say="Also checks the boards Discover finds">
        <ScreeningModelForm key={screening.model} screening={screening} />
      </Field>
      <Field label="Waiting to be screened">
        {screening.waiting}
        {screening.unscreened > 0 && ` (${screening.unscreened} never screened yet)`}
        {!screening.has_google_key && (
          <span className="missing">
            {' '}
            <a href={sectionHref('accounts')}>Add a Google key</a> to screen them.
          </span>
        )}
        {screening.has_google_key && (
          <p className="hint">
            Paced for Google's {screening.google_paid_tier ? 'paid' : 'free'} tier.{' '}
            <a href={sectionHref('accounts')}>Change it in Accounts</a>
          </p>
        )}
        {screening.has_google_key && !screening.has_rules && (
          <span className="missing">
            {' '}
            Name a Target Title and an Acceptable Location in your{' '}
            <a href="#/screening-rules">Screening Rules</a>.
          </span>
        )}
      </Field>
      <Advanced
        what="How strict Screening is"
        saved={screening.posting_thresholds}
        shipped={screening.models.find((each) => each.model === screening.model)?.posting}
      >
        <PostingThresholdsForm key={screening.model} screening={screening} />
      </Advanced>
    </>
  )
}
