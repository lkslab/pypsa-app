import { LogOut, Settings, Shield } from "lucide-react"
import { useNavigate } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth, logout } from "@/stores/auth"
import { useThemeStore } from "@/stores/theme"
import { useDockStore } from "@/stores/docks"
import { isToolEnabled, toolById, useToolCtx } from "@/tools/registry"
import type { ToolDefinition } from "@/tools/types"
import { useShownTool } from "./Dock"
import { ToolBadge, ToolContextMenu } from "./ToolChrome"
import { isToolDragData, type ToolDragData, type ToolTabDropData, type ToolTailDropData } from "./use-tool-drop"
import { useEdgeDraggable, useHoverDropTarget } from "./use-edge-drag"
import { cn } from "@/lib/utils"

/**
 * The rail switches the primary side bar, so it lists whatever tools live there —
 * move one out and its icon goes with it.
 */
function RailButton({ tool, active }: { tool: ToolDefinition; active: boolean }) {
  const setActive = useDockStore((s) => s.setActive)
  const setDockOpen = useDockStore((s) => s.setDockOpen)
  const Icon = tool.icon
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLDivElement>({
    dragData: { type: "tool", toolId: tool.id, fromDock: "left" } satisfies ToolDragData,
    dropData: { type: "tool-tab", dock: "left", toolId: tool.id } satisfies ToolTabDropData,
    allowedEdges: ["top", "bottom"],
    canDrop: isToolDragData,
    isSelf: (source) => source.toolId === tool.id,
  })

  return (
    <ToolContextMenu tool={tool}>
      <div ref={ref} className={cn("relative", dragging && "opacity-40")}>
        {closestEdge && (
          <span
            className={cn(
              "pointer-events-none absolute inset-x-1 z-10 h-0.5 bg-primary",
              closestEdge === "top" ? "-top-px" : "-bottom-px",
            )}
          />
        )}
        <Tooltip>
          <TooltipTrigger
            render={
              <button
                aria-label={tool.title}
                aria-pressed={active}
                onClick={() => {
                  // Clicking the active tool collapses the side bar, like VS Code.
                  if (active) setDockOpen("left", false)
                  else {
                    setActive("left", tool.id)
                    setDockOpen("left", true)
                  }
                }}
                className={cn(
                  "relative flex h-12 w-12 items-center justify-center text-muted-foreground transition-colors hover:text-foreground",
                  active && "text-foreground",
                )}
              />
            }
          >
            {active && <span className="absolute left-0 top-0 h-full w-0.5 bg-primary" />}
            <Icon className="size-6" strokeWidth={1.5} />
            <ToolBadge tool={tool} variant="rail" />
          </TooltipTrigger>
          <TooltipContent side="right">{tool.title}</TooltipContent>
        </Tooltip>
      </div>
    </ToolContextMenu>
  )
}

export function ActivityBar() {
  const { mode, user, canAdminister } = useAuth()
  const navigate = useNavigate()
  const { setTheme, isDark } = useThemeStore()
  const ctx = useToolCtx()
  const leftTools = useDockStore((s) => s.docks.left.tools)
  const leftOpen = useDockStore((s) => s.docks.left.open)
  // Mark whichever tool the side bar is really showing, not the stored one. When
  // the session disables the stored tool the dock falls back, and the rail has to
  // agree with it.
  const shown = useShownTool("left")

  const items = leftTools.map((id) => toolById[id]).filter((tool) => isToolEnabled(tool, ctx))

  // The rail is the always-mounted way into the left dock, so past the last icon
  // it appends — this is also how a drag reaches a closed or emptied side bar.
  const { ref: tailRef, over } = useHoverDropTarget<HTMLDivElement>({
    dropData: { type: "tool-tail", dock: "left" } satisfies ToolTailDropData,
    canDrop: isToolDragData,
  })

  return (
    <div className="flex w-12 shrink-0 flex-col items-center border-r border-chrome-border bg-chrome print:hidden">
      <div ref={tailRef} className={cn("flex min-h-12 w-full flex-col items-center", over && "bg-primary/10")}>
        {items.map((tool) => (
          <RailButton key={tool.id} tool={tool} active={leftOpen && shown?.id === tool.id} />
        ))}
      </div>

      <div className="mt-auto flex flex-col items-center">
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <button
                aria-label="Manage"
                className="flex h-12 w-12 items-center justify-center text-muted-foreground transition-colors hover:text-foreground"
              />
            }
          >
            <Settings className="size-6" strokeWidth={1.5} />
          </DropdownMenuTrigger>
          <DropdownMenuContent side="right" align="end">
            <DropdownMenuItem onClick={() => navigate("/settings")}>
              <Settings className="size-4" />
              Settings
            </DropdownMenuItem>
            {canAdminister && (
              <DropdownMenuItem onClick={() => navigate("/admin/users")}>
                <Shield className="size-4" />
                Admin
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => setTheme(isDark ? "light" : "dark")}>
              Switch to {isDark ? "light" : "dark"} theme
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>

        {mode === "authenticated" && user && (
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<button aria-label="Account" className="flex h-12 w-12 items-center justify-center" />}
            >
              <Avatar className="size-6">
                <AvatarImage src={user.avatar_url ?? undefined} />
                <AvatarFallback className="text-[10px]">
                  {user.username.slice(0, 2).toUpperCase()}
                </AvatarFallback>
              </Avatar>
            </DropdownMenuTrigger>
            <DropdownMenuContent side="right" align="end">
              <DropdownMenuLabel>
                <div className="flex flex-col">
                  <span>{user.username}</span>
                  <span className="text-xs font-normal text-muted-foreground">{user.email}</span>
                </div>
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onClick={logout}>
                <LogOut className="size-4" />
                Log out
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
    </div>
  )
}
