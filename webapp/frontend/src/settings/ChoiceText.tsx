import type { ModelChoiceBody, OfferedModelRead } from '../api/types.gen'
import { offeredModel } from '../ModelChoiceFields'

/** A model choice as text: the model's name when it is offered, its id and the effort. */
export function ChoiceText({ choice, models }: { choice: ModelChoiceBody; models: OfferedModelRead[] }) {
  const model = offeredModel(models, choice)
  return (
    <span>
      {model ? `${model.display_name} ` : ''}
      <code>{choice.model}</code>,{' '}
      {choice.effort ? `effort ${choice.effort}` : 'Provider default effort'}
    </span>
  )
}
