/**
 * The source picker: a scrollable listbox over one channel's picker
 * vocabulary, shared by the channel chips and the More popover. Pure props
 * in, rendered DOM out - no query harness needed.
 */
import { Clock, Lock } from "lucide-react"
import { cn } from "@/lib/utils"
import { formatSourceRef, type PickerGroup, type SourceRef } from "./encoding"

/** Trailing hint on a locked row: a lock glyph plus why it is disabled. Matches toolbar.tsx's LockedHint. */
function LockedHint() {
  return (
    <span className="ml-auto flex items-center gap-1 pl-4 text-xs text-muted-foreground">
      <Lock className="size-3" />
      needs a solve
    </span>
  )
}

function rowClassName(selected: boolean) {
  return cn(
    "flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:bg-transparent",
    selected && "bg-accent",
  )
}

export function SourcePicker(props: {
  groups: PickerGroup[]
  value: SourceRef | null
  onChange: (ref: SourceRef | null) => void
}) {
  const { groups, value, onChange } = props
  const valueKey = value ? formatSourceRef(value) : null

  return (
    <div role="listbox" className="max-h-72 overflow-y-auto">
      <button type="button" role="option" aria-selected={valueKey === null} onClick={() => onChange(null)} className={rowClassName(valueKey === null)}>
        None
      </button>
      {groups.map((group) => (
        <div key={group.label}>
          <div className="px-2 pt-2 pb-1 text-xs font-medium text-muted-foreground">{group.label}</div>
          {group.items.map((item) => {
            const key = formatSourceRef(item.ref)
            const selected = valueKey !== null && key === valueKey
            return (
              <button
                key={key}
                type="button"
                role="option"
                aria-selected={selected}
                disabled={item.locked}
                onClick={() => onChange(item.ref)}
                className={rowClassName(selected)}
              >
                <span>{item.label}</span>
                {item.unit !== null && <span className="text-xs text-muted-foreground">{item.unit}</span>}
                {item.timeVarying && <Clock className="size-3 text-muted-foreground" aria-label="time-varying" />}
                {item.locked && <LockedHint />}
              </button>
            )
          })}
        </div>
      ))}
    </div>
  )
}
