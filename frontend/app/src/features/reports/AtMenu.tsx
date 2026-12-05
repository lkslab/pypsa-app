/**
 * The `@`-triggered reference picker's popup, grouped by kind in the same
 * order `useAtItems` returns them. Plugin wiring lives in `doc/extensions.ts`.
 */
import { KINDS, type RefKind } from "@/components/references/kinds"
import { RunStatusDot } from "@/components/run-status"
import { cn } from "@/lib/utils"
import type { AtItem } from "./at-items"
import type { SuggestionMenuProps } from "./doc/extensions"

const GROUPS: { kind: RefKind; heading: string }[] = [
  { kind: "run", heading: "Runs" },
  { kind: "network", heading: "Networks" },
  { kind: "report", heading: "Reports" },
]

/** `status` is always set on a `run` item, `fetchRunItems` is the only producer of that kind. */
function itemIcon(item: AtItem) {
  if (item.kind === "run") return <RunStatusDot status={item.status!} className="size-3.5" />
  return KINDS[item.kind].Icon(undefined)
}

export function AtMenu({
  items,
  selectedIndex,
  onHighlight,
  onSelect,
}: SuggestionMenuProps<AtItem>) {
  if (items.length === 0) return null

  let index = -1

  return (
    <div
      role="listbox"
      aria-label="Insert reference"
      className="w-80 overflow-hidden rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10"
    >
      {GROUPS.map(({ kind, heading }) => {
        const rows = items.filter((item) => item.kind === kind)
        if (rows.length === 0) return null
        return (
          <div key={kind}>
            <div className="px-2 pt-1.5 pb-1 text-xs font-medium text-muted-foreground">
              {heading}
            </div>
            {rows.map((item) => {
              index += 1
              const itemIndex = index
              const highlighted = itemIndex === selectedIndex
              return (
                <button
                  key={item.id}
                  type="button"
                  role="option"
                  aria-selected={highlighted}
                  onMouseEnter={() => onHighlight(itemIndex)}
                  onClick={() => onSelect(item)}
                  className={cn(
                    // eslint-disable-next-line design/focus-pairing -- keyboard menu: focus stays in the editor, the active item is highlighted instead
                    "flex w-full cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-hidden select-none pointer-coarse:min-h-11",
                    highlighted && "bg-muted text-foreground",
                  )}
                >
                  {itemIcon(item)}
                  <span className="min-w-0 flex-1 truncate">{item.label}</span>
                  <span className="max-w-28 shrink truncate text-xs text-muted-foreground">
                    {item.meta}
                  </span>
                </button>
              )
            })}
          </div>
        )
      })}
      <div className="border-t px-2 py-1.5 text-2xs text-muted-foreground">
        ↑↓ navigate · ↵ insert · esc close
      </div>
    </div>
  )
}
