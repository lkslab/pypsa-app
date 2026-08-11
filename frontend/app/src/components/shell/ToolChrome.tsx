import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuLabel,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { useDockStore } from "@/stores/docks"
import { DOCK_IDS, DOCK_LABELS, type ToolDefinition } from "@/tools/types"
import { cn } from "@/lib/utils"

/**
 * A tool's live badge. One instance per tool (keyed by id), so the optional badge
 * hook is called the same way on every render of that instance.
 */
export function ToolBadge({ tool, variant }: { tool: ToolDefinition; variant: "rail" | "tab" }) {
  const badge = tool.useBadge?.()
  if (!badge || (!badge.count && !badge.alert)) return null

  return (
    <span
      className={cn(
        "flex min-w-4 items-center justify-center px-1 text-[10px] font-medium tabular-nums text-white",
        badge.alert ? "bg-destructive" : "bg-primary",
        variant === "rail" ? "absolute bottom-2 right-2" : "self-center",
      )}
    >
      {badge.count || "!"}
    </span>
  )
}

/** Right-click a tool anywhere in the chrome to send it to another dock. */
export function ToolContextMenu({ tool, children }: { tool: ToolDefinition; children: React.ReactElement }) {
  // A string, not the docks object: subscribing to the object re-renders every rail
  // button and tab on any dock mutation.
  const current = useDockStore((s) => DOCK_IDS.find((d) => s.docks[d].tools.includes(tool.id)))
  const moveTool = useDockStore((s) => s.moveTool)

  return (
    <ContextMenu>
      <ContextMenuTrigger render={children} />
      <ContextMenuContent>
        <ContextMenuLabel className="text-xs text-muted-foreground">{tool.title}</ContextMenuLabel>
        <ContextMenuSeparator />
        {DOCK_IDS.map((dock) => (
          <ContextMenuItem
            key={dock}
            disabled={dock === current}
            onClick={() => moveTool(tool.id, dock)}
          >
            Move to {DOCK_LABELS[dock]}
          </ContextMenuItem>
        ))}
      </ContextMenuContent>
    </ContextMenu>
  )
}
