import { STUDY_TYPES } from "./study-types"

/**
 * The study types the assistant supports, as a scannable two-column list of
 * rows (glyph + label + one-line description). Picking a row only prefills the
 * composer with its starter prompt; the reader still decides whether to send.
 */
export function StudyTypeList({ onPick }: { onPick: (prompt: string) => void }) {
  return (
    <div className="grid gap-1 md:grid-cols-2">
      {STUDY_TYPES.map((study) => {
        const Icon = study.icon
        return (
          <button
            key={study.id}
            type="button"
            onClick={() => onPick(study.prompt)}
            className="flex items-start gap-3 rounded-lg px-3 py-2.5 text-left transition-colors hover:bg-list-item-hover max-md:min-h-11"
          >
            <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
            <span className="flex min-w-0 flex-col gap-0.5">
              <span className="text-sm font-medium">{study.label}</span>
              <span className="text-xs text-muted-foreground">{study.description}</span>
            </span>
          </button>
        )
      })}
    </div>
  )
}
