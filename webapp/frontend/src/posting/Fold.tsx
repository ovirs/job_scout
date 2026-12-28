import { type ReactNode, useState } from 'react'

/** A section of the posting's page under its title, folded unless `defaultOpen`: what matters of
 * it while it is folded goes in `glance`, beside the title. */
export function Fold({
  title,
  glance,
  defaultOpen = false,
  children,
}: {
  title: string
  glance?: ReactNode
  defaultOpen?: boolean
  children: ReactNode
}) {
  // As the page opened: from then on it is the user's to fold and unfold
  const [open] = useState(defaultOpen)
  return (
    <details className="fold" open={open}>
      <summary>
        <h3>{title}</h3>
        {glance}
      </summary>
      <div className="fold-body">{children}</div>
    </details>
  )
}
