/**
 * The `/`-triggered block menu's popup, rendered like the assistant
 * composer's `SlashMenu` (`features/assistant/SlashMenu.tsx`) but portaled
 * and positioned by `@tiptap/suggestion`'s own `mount` rather than a parent
 * component's state — the plugin wiring that drives this lives in
 * `doc/extensions.ts`, which is a plain `.ts` module and so cannot itself
 * hold JSX.
 */
import { cn } from "@/lib/utils"
import type { SlashItem } from "./slash-items"

export interface SlashMenuProps {
  items: SlashItem[]
  selectedIndex: number
  onHighlight: (index: number) => void
  onSelect: (item: SlashItem) => void
}

export function SlashMenu({ items, selectedIndex, onHighlight, onSelect }: SlashMenuProps) {
  if (items.length === 0) return null

  return (
    <div
      role="listbox"
      aria-label="Insert block"
      className="w-56 overflow-hidden rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10"
    >
      {items.map((item, index) => {
        const Icon = item.icon
        const highlighted = index === selectedIndex
        return (
          <button
            key={item.id}
            type="button"
            role="option"
            aria-selected={highlighted}
            onMouseEnter={() => onHighlight(index)}
            onClick={() => onSelect(item)}
            className={cn(
              "flex w-full cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-hidden select-none",
              highlighted && "bg-muted text-foreground",
            )}
          >
            <Icon className="size-4 shrink-0 text-muted-foreground" />
            {item.label}
          </button>
        )
      })}
    </div>
  )
}
