import { useRef } from "react"
import { cn } from "@/lib/utils"

/**
 * Edit-in-place for a name. Enter and blur commit, Escape cancels, and the
 * caller drops an empty result. `label` is the accessible name, since the
 * field has no visible one.
 */
export function RenameInput({
  initial,
  label,
  onDone,
  className,
}: {
  initial: string
  label: string
  onDone: (value: string | null) => void
  className?: string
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
      aria-label={label}
      className={cn(
        "w-full min-w-0 flex-1 rounded-sm border border-input bg-background px-1.5 py-0.5 text-sm focus-visible:-outline-offset-2",
        className,
      )}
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
