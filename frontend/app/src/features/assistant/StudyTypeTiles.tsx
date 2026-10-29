/**
 * The study-type panel under the new-chat composer (#355): one rounded surface
 * a shade off the page, tucked behind the composer's bottom edge, with the
 * tiles sitting on it bare, six across. A tile is a way of asking, not a mode:
 * clicking one marks it picked (`aria-pressed`, lifted off the panel) and
 * hands its id to the parent, which names it on the session the first send
 * creates; clicking it again clears the pick, another tile replaces it. The
 * composer's text is the reader's alone, a tile never writes into it.
 */
import { cn } from "@/lib/utils"
import { STUDY_TYPES } from "./study-types"

export function StudyTypeTiles({
  picked,
  onPick,
}: {
  /** The picked tile's id, null for none. */
  picked: string | null
  /** The new pick, null when the picked tile was clicked again. */
  onPick: (id: string | null) => void
}) {
  return (
    <div
      className="-mt-4 grid grid-cols-2 gap-1 rounded-2xl bg-surface-low px-2 pt-9 pb-2 sm:grid-cols-3 md:grid-cols-6 dark:bg-card"
      role="group"
      aria-label="Study type"
    >
      {STUDY_TYPES.map(({ id, label, icon: Icon }) => {
        const on = id === picked
        return (
          <button
            key={id}
            type="button"
            aria-pressed={on}
            className={cn(
              "flex flex-col items-center gap-2.5 rounded-lg border px-2 pt-3.5 pb-3 text-xs leading-tight transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              on
                ? "border-primary bg-primary/10 font-medium text-primary"
                : "border-transparent text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
            )}
            onClick={() => onPick(on ? null : id)}
          >
            <Icon className="size-7 shrink-0" />
            <span className="text-center">{label}</span>
          </button>
        )
      })}
    </div>
  )
}
