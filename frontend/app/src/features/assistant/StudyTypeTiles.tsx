/**
 * The study-type panel under the new-chat composer (#355): one rounded surface
 * a shade off the page, tucked behind the composer's bottom edge, with the
 * tiles sitting on it bare, six across. A tile is a way of asking, not a mode:
 * clicking one hands its id to the parent, which seeds the tile's sentence into
 * the composer; the reader edits and sends, and nothing of the tile reaches the
 * session, so a tile keeps no selected state.
 */
import { STUDY_TYPES } from "./study-types"

export function StudyTypeTiles({ onPick }: { onPick: (id: string) => void }) {
  return (
    <div
      className="-mt-4 grid grid-cols-2 gap-1 rounded-2xl bg-surface-low px-2 pt-9 pb-2 sm:grid-cols-3 md:grid-cols-6 dark:bg-card"
      role="group"
      aria-label="Study type"
    >
      {STUDY_TYPES.map(({ id, label, icon: Icon }) => (
        <button
          key={id}
          type="button"
          className="flex flex-col items-center gap-2.5 rounded-lg px-2 pt-3.5 pb-3 text-xs leading-tight text-muted-foreground transition-colors hover:bg-list-item-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          onClick={() => onPick(id)}
        >
          <Icon className="size-7 shrink-0" />
          <span className="text-center">{label}</span>
        </button>
      ))}
    </div>
  )
}
