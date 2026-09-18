import { useRef } from "react"

/**
 * Edit-in-place for a session name. Enter and blur commit, Escape cancels, and
 * the caller drops an empty result.
 */
export function RenameInput({
  initial,
  onDone,
}: {
  initial: string
  onDone: (value: string | null) => void
}) {
  const done = useRef(false)
  const finish = (value: string | null) => {
    if (done.current) return
    done.current = true
    onDone(value)
  }
  return (
    <input
      autoFocus
      defaultValue={initial}
      aria-label="Session name"
      className="w-full min-w-0 flex-1 rounded-sm border border-input bg-background px-1.5 py-0.5 text-sm outline-hidden"
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault()
          finish(e.currentTarget.value)
        } else if (e.key === "Escape") {
          e.preventDefault()
          finish(null)
        }
      }}
      onBlur={(e) => finish(e.currentTarget.value)}
    />
  )
}
