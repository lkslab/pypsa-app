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
    if (!el) return
    return combine(
      draggable({
        element: el,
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
  }, [])

  return { ref, dragging, closestEdge }
}

/**
 * A plain append target — the strip past the last item, a dock body, the edge
 * stand-in for a dock that is currently unmounted. No edge to compute: being
 * over it at all is the whole signal.
 */
export function useHoverDropTarget<E extends HTMLElement>({
  dropData,
  canDrop,
  isSelf = () => false,
}: {
  dropData: DragData
  canDrop: (source: DragData) => boolean
  /** Dragging within the target's own container highlights nothing. */
  isSelf?: (source: DragData) => boolean
}): { ref: RefObject<E | null>; over: boolean } {
  const ref = useRef<E>(null)
  const [over, setOver] = useState(false)

  const latest = useRef({ dropData, canDrop, isSelf })
  latest.current = { dropData, canDrop, isSelf }

  useEffect(() => {
    const el = ref.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => latest.current.canDrop(source.data),
      getData: () => latest.current.dropData,
      onDragEnter: ({ source }) => setOver(!latest.current.isSelf(source.data)),
      onDragLeave: () => setOver(false),
      onDrop: () => setOver(false),
    })
  }, [])

  return { ref, over }
}
