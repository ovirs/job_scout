import { useEffect, useEffectEvent, useState } from 'react'

/** Searches as the user types, a moment after they stop. `q` is what is searched for now. */
export function SearchInput({
  label,
  placeholder,
  q,
  onSearch,
}: {
  label: string
  placeholder: string
  q: string
  onSearch: (q: string) => void
}) {
  const [typed, setTyped] = useState(q)
  // A search that did not come from here replaces what was typed
  const [known, setKnown] = useState(q)
  if (q !== known) {
    setKnown(q)
    setTyped(q)
  }
  const search = useEffectEvent((next: string) => {
    setKnown(next)
    onSearch(next)
  })
  useEffect(() => {
    const next = typed.trim()
    if (next === q) return
    const timer = setTimeout(() => search(next), 250)
    return () => clearTimeout(timer)
  }, [typed, q])
  return (
    <input
      type="search"
      aria-label={label}
      placeholder={placeholder}
      value={typed}
      onChange={(event) => setTyped(event.target.value)}
    />
  )
}
