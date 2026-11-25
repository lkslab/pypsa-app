/**
 * The two drag-and-drop shapes the shell uses, so the wiring is written once.
 * Both are element-level: the drop *resolution* still lives in the monitors
 * (use-tab-drop.ts, use-tool-drop.ts), which is where indices are worked out.
 *
 * Payloads and predicates are read through a ref at drag time rather than
 * captured in the effect, because pragmatic-drag-and-drop calls them lazily —
 * so the listeners attach once per element instead of re-attaching whenever a
 * tab's index or a tool's dock changes mid-render.
 */
import { useEffect, useRef, useState, type RefObject } from "react"
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine"
import { draggable, dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import {
  attachClosestEdge,
  extractClosestEdge,
  type Edge,
} from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"

type DragData = Record<string | symbol, unknown>

interface EdgeDraggableOptions {
  /** What this element puts on the wire when dragged. */
  dragData: DragData
  /** What a drop on this element means, before the edge is attached. */
  dropData: DragData
  /** left/right for a horizontal strip, top/bottom for a vertical rail. */
  allowedEdges: Edge[]
  canDrop: (source: DragData) => boolean
  /** Dropping an item on itself is a no-op, so no indicator is shown. */
  isSelf: (source: DragData) => boolean
  /** Restrict the drag to this child (a grip) instead of the whole element. */
  handle?: RefObject<HTMLElement | null>
  /** Attach the listeners only while true (a handle that mounts later). Defaults to true. */
  enabled?: boolean
}

/**
 * An element that is both a drag handle and a reorder target, reporting which
 * edge the pointer is nearest so the caller can draw the insertion line.
 */
export function useEdgeDraggable<E extends HTMLElement>({
  dragData,
  dropData,
  allowedEdges,
  canDrop,
  isSelf,
  handle,
  enabled = true,
}: EdgeDraggableOptions): {
  ref: RefObject<E | null>
  dragging: boolean
  closestEdge: Edge | null
} {
  const ref = useRef<E>(null)
  const [dragging, setDragging] = useState(false)
  const [closestEdge, setClosestEdge] = useState<Edge | null>(null)

  const latest = useRef({ dragData, dropData, allowedEdges, canDrop, isSelf })
  latest.current = { dragData, dropData, allowedEdges, canDrop, isSelf }

  useEffect(() => {
    const el = ref.current
    if (!el || !enabled) return
    return combine(
      draggable({
        element: el,
        dragHandle: handle?.current ?? undefined,
        getInitialData: () => latest.current.dragData,
        onDragStart: () => setDragging(true),
        onDrop: () => setDragging(false),
      }),
      dropTargetForElements({
        element: el,
        canDrop: ({ source }) => latest.current.canDrop(source.data),
        getData: ({ input, element }) =>
          attachClosestEdge(latest.current.dropData, {
            input,
            element,
            allowedEdges: latest.current.allowedEdges,
          }),
        onDrag: ({ self, source }) =>
          setClosestEdge(latest.current.isSelf(source.data) ? null : extractClosestEdge(self.data)),
        onDragLeave: () => setClosestEdge(null),
        onDrop: () => setClosestEdge(null),
      }),
    )
  }, [enabled, handle])

  return { ref, dragging, closestEdge }
}
