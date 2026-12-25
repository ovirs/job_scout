import { costText } from '../ModelPrices'
import { AccountsSection } from './AccountsSection'
import { DiscoverSection } from './DiscoverSection'
import { DiscoveryDraftProvider } from './DiscoveryDraft'
import { ModelsSection } from './ModelsSection'
import { type Overview, runsOn, spentThisMonth, useOverview } from './overview'
import { type Problem, ProblemNotice, problems } from './problems'
import { ScreenSection } from './ScreenSection'
import { SECTION_NAMES, type Section, STAGES, type Stage, sectionHref } from './sections'
import { StepSection } from './StepSection'

/** What each stage does to a posting, in a few words. */
const DOES: Record<Stage, string> = {
  discover: 'Finds companies',
  screen: 'Drops what does not fit',
  read: 'Pulls out the facts',
  evaluate: 'Judges the fit',
  write: 'Drafts Cover Letters',
}

/** The Settings page: how the app is set up to run, in sections that follow a posting through
 * it. It stays in place from one section to the next, and with it the changes to how Discovery
 * searches that are not saved yet. */
export function SettingsPage({ section }: { section: Section }) {
  const { overview, failed } = useOverview()
  const found = problems(overview)

  return (
    <section>
      <h2>Settings</h2>
      <p className="hint">
        What happens to a posting, from left to right. Pick a stage to change how it works.
      </p>
      <SectionsBar current={section} overview={overview} problems={found} />
      {failed && (
        <p role="alert">Not everything could be loaded, so something wrong may not be marked.</p>
      )}
      <DiscoveryDraftProvider>
        <div className="panel settings-section">
          <SectionContent section={section} problems={found} />
        </div>
      </DiscoveryDraftProvider>
    </section>
  )
}

function SectionContent({ section, problems }: { section: Section; problems: Problem[] }) {
  if (section === 'accounts') return <AccountsSection problems={problems} />
  if (section === 'models') return <ModelsSection problems={problems} />
  return (
    <>
      {problems
        .filter((each) => each.stages.includes(section))
        .map((each) => (
          <ProblemNotice key={each.id} problem={each} at={section} />
        ))}
      <StageContent key={section} stage={section} />
    </>
  )
}

function StageContent({ stage }: { stage: Stage }) {
  switch (stage) {
    case 'discover':
      return <DiscoverSection />
    case 'screen':
      return <ScreenSection />
    default:
      return <StepSection stage={stage} />
  }
}

/** The stages in the order a posting goes through them, over the sections they share. */
function SectionsBar({
  current,
  overview,
  problems,
}: {
  current: Section
  overview: Overview
  problems: Problem[]
}) {
  const { providers, searchProviders, models, usage } = overview
  const accounts = providers && searchProviders && [...providers, ...searchProviders]
  const offered = models?.providers.flatMap((each) => each.models).filter((each) => !each.hidden)
  const link = (section: Section) => ({
    href: sectionHref(section),
    'aria-current': section === current ? ('page' as const) : undefined,
  })

  return (
    <nav aria-label="Settings">
      <ol className="stages">
        {STAGES.map((stage) => (
          <li key={stage}>
            <a {...link(stage)}>
              <span className="stage-name">
                {SECTION_NAMES[stage]}
                <Mark problems={problems.filter((each) => each.stages.includes(stage))} />
              </span>
              <span className="hint">{DOES[stage]}</span>
              <span className="stage-runs-on">{runsOn(stage, overview) ?? '…'}</span>
              <span className="hint">
                {usage ? costText(spentThisMonth(usage, stage)) : '…'} this month
              </span>
            </a>
          </li>
        ))}
      </ol>
      <div className="shared-sections">
        <a {...link('accounts')}>
          <strong>{SECTION_NAMES.accounts}</strong>
          <Mark problems={problems.filter((each) => each.fix === 'accounts')} />
          <span className="hint">
            {accounts
              ? `${accounts.filter((each) => each.key).length} of ${accounts.length} keys`
              : '…'}
            , {usage ? costText(spentThisMonth(usage)) : '…'} spent this month
          </span>
        </a>
        <a {...link('models')}>
          <strong>{SECTION_NAMES.models}</strong>
          <Mark problems={problems.filter((each) => each.fix === 'models')} />
          <span className="hint">{offered?.length ?? '…'} offered to the stages above</span>
        </a>
      </div>
    </nav>
  )
}

/** Marks an entry of the bar that something is wrong with, and says what. */
function Mark({ problems }: { problems: Problem[] }) {
  if (problems.length === 0) return null
  const what = problems.map((each) => each.title).join('. ')
  const tone = problems.some((each) => each.tone === 'bad') ? 'bad' : 'warn'
  return (
    <span className={`mark ${tone}`} title={what}>
      <span aria-hidden="true">!</span>
      <span className="visually-hidden">{what}</span>
    </span>
  )
}
