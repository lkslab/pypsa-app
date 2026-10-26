/**
 * The tile grid under the new-chat composer: one button per study type, icon
 * above the label. A tile is a way of asking, not a mode: clicking one hands
 * its id to the parent, which seeds the tile's sentence into the composer; the
 * reader edits and sends, and nothing of the tile reaches the session.
 */
import { STUDY_TYPES } from "./study-types"

export function StudyTypeTiles({ onPick }: { onPick: (id: string) => void }) {
  return (
    <div className="grid grid-cols-4 gap-2 max-md:grid-cols-2" role="group" aria-label="Study type">
      {STUDY_TYPES.map(({ id, label, icon: Icon }) => (
        <button
          key={id}
          type="button"
          className="flex flex-col items-center gap-2 rounded-lg border border-border bg-card px-2 py-3 text-xs text-muted-foreground transition-colors hover:bg-list-item-hover hover:text-foreground"
          onClick={() => onPick(id)}
        >
          <Icon className="size-5" aria-hidden="true" />
          <span className="text-center leading-tight">{label}</span>
        </button>
      ))}
    </div>
  )
}
