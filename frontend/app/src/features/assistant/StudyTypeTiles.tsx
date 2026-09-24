/**
 * The tile grid under the new-chat composer: one button per study type, icon
 * above the label, single select. Clicking the selected tile clears it. The
 * selection is the parent's, the same state its composer chip shows.
 */
import { cn } from "@/lib/utils"
import { STUDY_TYPES } from "./study-types"

export function StudyTypeTiles({
  value,
  onChange,
}: {
  value: string | null
  onChange: (id: string | null) => void
}) {
  return (
    <div className="grid grid-cols-4 gap-2 max-md:grid-cols-2" role="group" aria-label="Study type">
      {STUDY_TYPES.map(({ id, label, icon: Icon }) => {
        const selected = value === id
        return (
          <button
            key={id}
            type="button"
            aria-pressed={selected}
            className={cn(
              "flex flex-col items-center gap-2 rounded-lg border px-2 py-3 text-xs transition-colors",
              selected
                ? "border-ring bg-accent text-foreground"
                : "border-border bg-card text-muted-foreground hover:bg-list-item-hover hover:text-foreground",
            )}
            onClick={() => onChange(selected ? null : id)}
          >
            <Icon className="size-5" aria-hidden="true" />
            <span className="text-center leading-tight">{label}</span>
          </button>
        )
      })}
    </div>
  )
}
