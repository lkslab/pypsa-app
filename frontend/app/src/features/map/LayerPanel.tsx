import { useEffect, useRef } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { extractClosestEdge } from "@atlaskit/pragmatic-drag-and-drop-hitbox/closest-edge"
import { X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { LAYER_DRAG, LayerRow } from "./LayerRow"
import type { LayerRow as Row } from "./model"

interface PanelBase {
  rows: Row[]
  onOpacity(entryId: string, opacity: number): void
  onClose(): void
}

interface EditPanel extends PanelBase {
  mode?: "edit"
  editable: boolean
  onToggle(entryId: string): void
  onRemove(entryId: string): void
  /** The new top-first order of every entry id. */
  onReorder(entryIds: string[]): void
}

/** Read-only: rows without grip, eye, remove or move, and no drag monitor. */
interface StaticPanel extends PanelBase {
  mode: "static"
}

/** The floating card of layers, top-first, in the network inspector's card recipe and width. */
export function LayerPanel(props: EditPanel | StaticPanel) {
  const { rows, onOpacity, onClose } = props
  const edit = props.mode === "static" ? null : props
  const ids = rows.map((r) => r.entryId)

  const place = (from: string, to: string, edge: "top" | "bottom") => {
    if (!edit || from === to) return
    const next = ids.filter((id) => id !== from)
    next.splice(next.indexOf(to) + (edge === "bottom" ? 1 : 0), 0, from)
    if (next.every((id, i) => id === ids[i])) return
    edit.onReorder(next)
  }
  const latest = useRef(place)
  latest.current = place

  const monitored = !!edit
  useEffect(
    () =>
      monitored
        ? monitorForElements({
            canMonitor: ({ source }) => source.data.type === LAYER_DRAG,
            onDrop: ({ source, location }) => {
              const target = location.current.dropTargets[0]
              if (!target) return
              const edge = extractClosestEdge(target.data)
              if (edge !== "top" && edge !== "bottom") return
              latest.current(String(source.data.entryId), String(target.data.entryId), edge)
            },
          })
        : undefined,
    [monitored],
  )

  return (
    <div className="pointer-events-auto animate-in fade-in slide-in-from-right-4 flex min-h-0 w-72 flex-col overflow-y-auto rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10 duration-200">
      <div className="mb-1 flex items-center justify-between gap-2">
        <div className="truncate text-sm font-medium">Layers</div>
        <IconButton label="Close layers" size="icon-sm" variant="ghost" onClick={onClose}>
          <X className="size-3.5" />
        </IconButton>
      </div>
      <ul className="flex flex-col">
        {rows.map((row, i) => (
          <LayerRow
            key={row.entryId}
            row={row}
            onToggle={edit ? () => edit.onToggle(row.entryId) : undefined}
            onOpacity={(v) => onOpacity(row.entryId, v)}
            edit={
              edit?.editable
                ? {
                    onRemove: () => edit.onRemove(row.entryId),
                    onMove: (delta) => {
                      const to = ids[i + delta]
                      if (to) place(row.entryId, to, delta < 0 ? "top" : "bottom")
                    },
                  }
                : undefined
            }
          />
        ))}
      </ul>
    </div>
  )
}
