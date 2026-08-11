import { useEffect, useState } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import { useDockStore } from "@/stores/docks"
import type { DockId, ToolId } from "@/tools/types"

/** Drag payload of a dock tool (a header tab, a rail icon, the left title). */
export interface ToolDragData extends Record<string | symbol, unknown> {
  type: "tool"
  toolId: ToolId
  fromDock: DockId
}

/** A drop on a specific tool's tab or rail button, resolved with a closest edge. */
export interface ToolTabDropData extends Record<string | symbol, unknown> {
  type: "tool-tab"
  dock: DockId
  toolId: ToolId
}

/** A drop that appends: header tail, dock body, rail column, hidden-dock edge strip. */
export interface ToolTailDropData extends Record<string | symbol, unknown> {
  type: "tool-tail"
  dock: DockId
}

export const isToolDragData = (data: Record<string | symbol, unknown>): data is ToolDragData => data.type === "tool"

/** What a drop should do to the store, or null for a drop that changes nothing. */
export type ToolDropAction = { toolId: ToolId; dock: DockId; index?: number } | null

/**
 * Where a tool drop lands. Pure, and given each dock's tool list rather than
 * the store, so the index arithmetic can be checked without a drag library.
 * Drops carry tool ids, not indices, because the rendered strips are filtered
 * views of the store and only the full list can say where a tool really sits.
 */
export function resolveToolDrop(
  src: ToolDragData,
  targetData: Record<string | symbol, unknown>,
  edge: string | null,
  toolsIn: (dock: DockId) => ToolId[],
): ToolDropAction {
  if (targetData.type === "tool-tab") {
    const dst = targetData as ToolTabDropData
    const tools = toolsIn(dst.dock)
    let at = tools.indexOf(dst.toolId) + (edge === "right" || edge === "bottom" ? 1 : 0)
    if (src.fromDock === dst.dock) {
      // Removing the tool first shifts everything after it left by one.
      const from = tools.indexOf(src.toolId)
      if (from < at) at -= 1
      if (at === from) return null
    }
    return { toolId: src.toolId, dock: dst.dock, index: at }
  }

  if (targetData.type === "tool-tail") {
    const dst = targetData as ToolTailDropData
    const tools = toolsIn(dst.dock)
    if (src.fromDock === dst.dock && tools.indexOf(src.toolId) === tools.length - 1) return null
    return { toolId: src.toolId, dock: dst.dock }
  }

  return null
}

/**
 * The one resolver for every tool drop, mirroring useTabDropMonitor. Drop targets
 * are self-describing; drops carry tool ids, not indices — the rendered strips are
 * filtered views of the store, so indices are resolved here at drop time.
 * Mounted once, in Workbench. Returns whether a tool drag is in flight, so the
 * shell can raise drop strips for docks that are currently unmounted.
 */
export function useToolDropMonitor(): boolean {
  const [dragging, setDragging] = useState(false)

  useEffect(
    () =>
      monitorForElements({
        canMonitor: ({ source }) => isToolDragData(source.data),
        onDragStart: () => setDragging(true),
        onDrop: ({ source, location }) => {
          setDragging(false)
          const target = location.current.dropTargets[0]
          if (!target || !isToolDragData(source.data)) return
          const s = useDockStore.getState()
          const action = resolveToolDrop(
            source.data,
            target.data,
            extractClosestEdge(target.data),
            (dock) => s.docks[dock].tools,
          )
          if (action) s.moveTool(action.toolId, action.dock, action.index)
        },
      }),
    [],
  )

  return dragging
}
