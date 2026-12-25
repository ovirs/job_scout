import { age } from './age'

/** Set by the frontend's Dockerfile; a dev server has neither. */
const COMMIT: string = import.meta.env.VITE_APP_COMMIT || 'dev'
const BUILT_AT: string | undefined = import.meta.env.VITE_APP_BUILT_AT

/** The commit the running app was built from, and when it was built. */
export function AppVersion() {
  return (
    <div className="app-version" role="group" aria-label="App version">
      {COMMIT === 'dev' ? (
        COMMIT
      ) : (
        <a
          href={`https://github.com/ovirs/job_scout/commit/${COMMIT}`}
          target="_blank"
          rel="noreferrer"
        >
          {COMMIT.slice(0, 7)}
        </a>
      )}
      {BUILT_AT && (
        <>
          {' · updated '}
          <time dateTime={BUILT_AT} title={new Date(BUILT_AT).toLocaleString()}>
            {age(BUILT_AT)}
          </time>
        </>
      )}
    </div>
  )
}
