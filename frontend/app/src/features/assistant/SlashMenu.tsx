import { Check } from "lucide-react"
import { cn } from "@/lib/utils"
import type { SlashCommand } from "./slash-commands"

/**
 * The `/`-triggered command list, anchored above the composer. Selection and
 * highlight are owned by the caller (`ChatPane`) so arrow keys can move the
 * highlight from the textarea's own key handler without the menu taking focus.
 * `activeSkill` marks the entry already on for this session as active, and
 * `options` (the session's `skill_options`) says which moves are open right
 * now; every other entry is disabled.
 */
export function SlashMenu({
  items,
  activeSkill,
  options,
  highlightedIndex,
  onHighlight,
  onSelect,
}: {
  items: SlashCommand[]
  activeSkill: string | null | undefined
  options: readonly (string | null)[]
  highlightedIndex: number
  onHighlight: (index: number) => void
  onSelect: (command: string) => void
}) {
  if (items.length === 0) return null

  return (
    <div
      role="listbox"
      aria-label="Slash commands"
      className="absolute inset-x-0 bottom-full z-50 mb-2 overflow-hidden rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10"
    >
      {items.map((item, index) => {
        const active = item.target === (activeSkill ?? null)
        const disabled = active || !options.includes(item.target)
        const highlighted = index === highlightedIndex
        return (
          <button
            key={item.command}
            type="button"
            role="option"
            aria-selected={highlighted}
            aria-disabled={disabled}
            disabled={disabled}
            onMouseEnter={() => onHighlight(index)}
            onClick={() => onSelect(item.command)}
            className={cn(
              "flex w-full cursor-default items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-hidden select-none",
              highlighted && !disabled && "bg-muted text-foreground",
              disabled && "cursor-not-allowed text-muted-foreground opacity-60",
            )}
          >
            <span className="flex flex-col">
              <span className="font-medium">{item.label}</span>
              <span className="text-xs text-muted-foreground">{item.description}</span>
            </span>
            {active && <Check className="size-4 shrink-0" aria-label="Active" />}
          </button>
        )
      })}
    </div>
  )
}
