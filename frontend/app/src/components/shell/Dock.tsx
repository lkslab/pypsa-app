import { Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { X } from "lucide-react"
import { draggable, dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { ErrorBoundary } from "@/components/ErrorBoundary"
import { Spinner } from "@/components/ui/spinner"
import { useDockStore } from "@/stores/docks"
import { isToolEnabled, toolById, useToolCtx } from "@/tools/registry"
import type { DockId, ToolDefinition } from "@/tools/types"
import { TitleAction } from "@/components/list-rows"
import { ToolBadge, ToolContextMenu } from "./ToolChrome"
import { isToolDragData, type ToolDragData, type ToolTabDropData, type ToolTailDropData } from "./use-tool-drop"
import { useEdgeDraggable, useHoverDropTarget } from "./use-edge-drag"
import { cn } from "@/lib/utils"

/** The tools a dock can show. Whatever it holds, minus what the session disables. */
export function useVisibleTools(dock: DockId): ToolDefinition[] {
  const ids = useDockStore((s) => s.docks[dock].tools)
  const ctx = useToolCtx()

  return ids.map((id) => toolById[id]).filter((tool) => isToolEnabled(tool, ctx))
}

/**
 * The tool a dock is actually showing. Derived, never written back, so a stored
 * choice the session disables falls back without losing itself. Anything that marks
 * a tool as current must ask here, the dock header and the activity bar included,
 * or it ends up pointing at a tool the dock isn't showing.
 */
export function useShownTool(dock: DockId): ToolDefinition | undefined {
  const tools = useVisibleTools(dock)
  const stored = useDockStore((s) => s.docks[dock].active)
  return tools.find((t) => t.id === stored) ?? tools[0]
}

/** A dock whose tools are all disabled is not rendered, open or not. */
export function useDockVisible(dock: DockId) {
  const open = useDockStore((s) => s.docks[dock].open)
  const tools = useVisibleTools(dock)
  return open && tools.length > 0
}

function ToolTab({ dock, tool, active }: { dock: DockId; tool: ToolDefinition; active: boolean }) {
  const setActive = useDockStore((s) => s.setActive)
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLButtonElement>({
    dragData: { type: "tool", toolId: tool.id, fromDock: dock } satisfies ToolDragData,
    dropData: { type: "tool-tab", dock, toolId: tool.id } satisfies ToolTabDropData,
    allowedEdges: ["left", "right"],
    canDrop: isToolDragData,
    isSelf: (source) => source.toolId === tool.id,
  })

  return (
    <ToolContextMenu tool={tool}>
      <button
        ref={ref}
        onClick={() => setActive(dock, tool.id)}
        aria-selected={active}
        role="tab"
        className={cn(
          "relative flex items-center gap-1.5 text-[11px] uppercase tracking-wide transition-colors",
          active
            ? "text-foreground after:absolute after:inset-x-0 after:bottom-0 after:h-px after:bg-foreground"
            : "text-muted-foreground hover:text-foreground",
          dragging && "opacity-40",
        )}
      >
        {closestEdge && (
          <span
            className={cn(
              "pointer-events-none absolute inset-y-1 z-10 w-0.5 bg-primary",
              closestEdge === "left" ? "-left-1.5" : "-right-1.5",
            )}
          />
        )}
        {tool.title}
        <ToolBadge tool={tool} variant="tab" />
      </button>
    </ToolContextMenu>
  )
}

/**
 * VS Code panel title bar (bottom/right): plain uppercase text tabs, the active
 * one marked by an underline, the active tool's own actions and a close button
 * on the right. The tab row doubles as an append drop target for tool drags.
 */
function DockTabsHeader({ dock, tools, active }: { dock: DockId; tools: ToolDefinition[]; active: ToolDefinition }) {
  const setDockOpen = useDockStore((s) => s.setDockOpen)
  const Actions = active.actions
  const tailRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = tailRef.current
    if (!el) return
    const data: ToolTailDropData = { type: "tool-tail", dock }
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => isToolDragData(source.data),
      getData: () => data,
    })
  }, [dock])

  return (
    <div className="flex h-[35px] shrink-0 items-stretch border-b border-chrome-border px-3">
      <div ref={tailRef} role="tablist" className="flex min-w-0 flex-1 items-stretch gap-3">
        {tools.map((tool) => (
          <ToolTab key={tool.id} dock={dock} tool={tool} active={tool.id === active.id} />
        ))}
      </div>
      <div className="ml-auto flex items-center gap-0.5">
        {Actions && (
          <Suspense fallback={null}>
            <Actions />
          </Suspense>
        )}
        <TitleAction label="Close panel" icon={X} onClick={() => setDockOpen(dock, false)} />
      </div>
    </div>
  )
}

/**
 * VS Code side bar title bar (left): the shown tool's title, no tabs — the
 * activity bar does the switching — and no close button (rail click or mod+B
 * collapses it). The title is the header-level drag handle for the shown tool.
 */
function DockTitleHeader({ active }: { active: ToolDefinition }) {
  const Actions = active.actions
  const ref = useRef<HTMLDivElement>(null)
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const data: ToolDragData = { type: "tool", toolId: active.id, fromDock: "left" }
    return draggable({
      element: el,
      getInitialData: () => data,
      onDragStart: () => setDragging(true),
      onDrop: () => setDragging(false),
    })
  }, [active.id])

  return (
    <div className="flex h-[35px] shrink-0 items-center border-b border-chrome-border px-3">
      <ToolContextMenu tool={active}>
        <div
          ref={ref}
          className={cn(
            "flex min-w-0 items-center gap-1.5 text-[11px] uppercase tracking-wide text-foreground",
            dragging && "opacity-40",
          )}
        >
          <span className="truncate">{active.title}</span>
          <ToolBadge tool={active} variant="tab" />
        </div>
      </ToolContextMenu>
      <div className="ml-auto flex items-center gap-0.5">
        {Actions && (
          <Suspense fallback={null}>
            <Actions />
          </Suspense>
        )}
      </div>
    </div>
  )
}

/**
 * The dock body doubles as an append drop target for tool drags, with a tint
 * overlay previewing the move. Same-dock drops still resolve (move to end) but
 * don't light up, mirroring the editor's same-group rule.
 */
function DockBodyDropZone({ dock, children }: { dock: DockId; children: ReactNode }) {
  const { ref, over } = useHoverDropTarget<HTMLDivElement>({
    dropData: { type: "tool-tail", dock } satisfies ToolTailDropData,
    canDrop: isToolDragData,
    isSelf: (source) => source.fromDock === dock,
  })

  return (
    <div ref={ref} data-dock-body={dock} className="relative min-h-0 flex-1 overflow-hidden">
      {children}
      {over && (
        <div className="pointer-events-none absolute inset-0 z-20 border border-primary/40 bg-primary/10" />
      )}
    </div>
  )
}

/** One container for all three docks — it renders whichever tools it is given. */
export function Dock({ dock }: { dock: DockId }) {
  const tools = useVisibleTools(dock)
  const active = useShownTool(dock)
  if (!active) return null

  const Body = active.component

  return (
    <div data-dock={dock} className="flex h-full flex-col bg-chrome print:hidden">
      {dock === "left" ? (
        <DockTitleHeader active={active} />
      ) : (
        <DockTabsHeader dock={dock} tools={tools} active={active} />
      )}
      <DockBodyDropZone dock={dock}>
        <ErrorBoundary key={active.id}>
          <Suspense fallback={<Spinner />}>
            <Body />
          </Suspense>
        </ErrorBoundary>
      </DockBodyDropZone>
    </div>
  )
}
