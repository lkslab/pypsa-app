import { Check } from "lucide-react"
import { cn } from "@/lib/utils"
import type { AgentOptionResponse } from "@/lib/api/client"

/** A `/`-triggered composer command, one per primary agent the session's
 * `agent_options` offers. */
export interface SlashCommand {
  /** Matched against the composer text as `/{command}`. */
  command: string
  label: string
  description: string
}

/** One `SlashCommand` per agent option, in the order the session sent them. */
export function slashCommandsFor(options: AgentOptionResponse[]): SlashCommand[] {
  return options.map((o) => ({
    command: o.name,
    label: `/${o.name}`,
    description: o.description,
  }))
}

/**
 * Commands matching the composer text, or `null` when the text does not
 * start with `/` (no menu at all). An empty (but non-null) array means the
 * typed text matched no command, so the caller still renders no menu.
 */
export function matchSlashCommands(value: string, commands: SlashCommand[]): SlashCommand[] | null {
  if (!value.startsWith("/")) return null
  const query = value.slice(1).toLowerCase()
  return commands.filter((c) => c.command.startsWith(query))
}

/**
 * The `/`-triggered command list, anchored above the composer. Selection and
 * highlight are owned by the caller (`ChatPane`) so arrow keys can move the
 * highlight from the textarea's own key handler without the menu taking focus.
 * `activeAgent` disables the entry already on for this session.
 */
export function SlashMenu({
  items,
  activeAgent,
  highlightedIndex,
  onHighlight,
  onSelect,
}: {
  items: SlashCommand[]
  activeAgent: string | null | undefined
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
        const active = item.command === activeAgent
        const highlighted = index === highlightedIndex
        return (
          <button
            key={item.command}
            type="button"
            role="option"
            aria-selected={highlighted}
            aria-disabled={active}
            disabled={active}
            onMouseEnter={() => onHighlight(index)}
            onClick={() => onSelect(item.command)}
            className={cn(
              "flex w-full cursor-default items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-hidden select-none",
              highlighted && !active && "bg-muted text-foreground",
              active && "cursor-not-allowed text-muted-foreground opacity-60",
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
