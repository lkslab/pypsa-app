import { useRef, useState } from "react"
import { Eye, EyeOff, GripVertical, X } from "lucide-react"
import { LegendBody } from "./LegendBody"
import { IconButton } from "@/components/icon-button"
import { Slider } from "@/components/ui/slider"
import { cn } from "@/lib/utils"
import { useEdgeDraggable } from "@/workspace/use-edge-drag"
import type { LayerRow as Row } from "./model"

/** The drag payload type shared by the rows and the panel's drop monitor. */
export const LAYER_DRAG = "layer"

export interface LayerRowProps {
  row: Row
  /** Absent for a viewer: no grip, no remove. */
  edit?: {
    onRemove(): void
    onMove(delta: -1 | 1): void
  }
  /** Absent in a static row: no eye. */
  onToggle?(): void
  onOpacity(opacity: number): void
}

/** One layer: grip, eye, title over a file chip, and a body with opacity, legend or state, and origin. */
export function LayerRow({ row, edit, onToggle, onOpacity }: LayerRowProps) {
  const [open, setOpen] = useState(true)
  const expanded = open && !row.hidden
  const grip = useRef<HTMLButtonElement>(null)
  const data = { type: LAYER_DRAG, entryId: row.entryId }
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLLIElement>({
    dragData: data,
    dropData: data,
    allowedEdges: ["top", "bottom"],
    canDrop: (source) => source.type === LAYER_DRAG,
    isSelf: (source) => source.entryId === row.entryId,
    handle: grip,
    enabled: !!edit,
  })
  return (
    <li
      ref={ref}
      className={cn(
        "group/row relative flex flex-col gap-2 border-b border-border py-2 last:border-b-0",
        dragging && "opacity-40",
      )}
    >
      {closestEdge && (
        <div
          aria-hidden
          className={cn(
            "pointer-events-none absolute inset-x-0 h-0.5 bg-primary",
            closestEdge === "top" ? "-top-px" : "-bottom-px",
          )}
        />
      )}
      <div className="flex items-center gap-1">
        {edit && (
          <button
            ref={grip}
            type="button"
            aria-label={`Reorder ${row.title}`}
            className="cursor-grab rounded-sm p-0.5 text-muted-foreground hover:bg-muted active:cursor-grabbing max-md:p-2.5"
            onKeyDown={(e) => {
              if (e.key === "ArrowUp" || e.key === "ArrowDown") {
                e.preventDefault()
                edit.onMove(e.key === "ArrowUp" ? -1 : 1)
              }
            }}
          >
            <GripVertical className="size-3.5" />
          </button>
        )}
        {onToggle && (
          <IconButton
            label={`${row.hidden ? "Show" : "Hide"} ${row.title}`}
            size="icon-sm"
            variant="ghost"
            className="max-md:size-11"
            onClick={onToggle}
          >
            {row.hidden ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
          </IconButton>
        )}
        <button
          type="button"
          aria-expanded={expanded}
          className={cn(
            "flex min-w-0 flex-1 flex-col items-start rounded-sm px-1 text-left hover:bg-muted",
            row.hidden && "text-muted-foreground",
          )}
          onClick={() => setOpen(!open)}
        >
          <span className="w-full truncate text-sm font-medium">{row.title}</span>
          {row.file && (
            <span className="w-full truncate font-mono text-2xs text-muted-foreground">
              {row.file}
            </span>
          )}
        </button>
        {edit && (
          <span className="opacity-0 group-hover/row:opacity-100 focus-within:opacity-100 max-md:opacity-100">
            <IconButton
              label={`Remove ${row.title}`}
              size="icon-sm"
              variant="ghost"
              className="max-md:size-11"
              onClick={edit.onRemove}
            >
              <X className="size-3.5" />
            </IconButton>
          </span>
        )}
      </div>
      {expanded && (
        <div className="flex flex-col gap-2 pl-2">
          {row.layer && (
            <div className="flex flex-col gap-1">
              <label htmlFor={`alpha-${row.entryId}`} className="text-2xs text-muted-foreground">
                Opacity
              </label>
              <Slider
                id={`alpha-${row.entryId}`}
                aria-label={`Opacity of ${row.title}`}
                min={0}
                max={1}
                step={0.05}
                value={row.opacity}
                onValueChange={(v) => onOpacity(Array.isArray(v) ? (v[0] ?? row.opacity) : v)}
              />
            </div>
          )}
          {row.stateText ? (
            <div className="text-xs text-muted-foreground">{row.stateText}</div>
          ) : row.legend ? (
            <div className="flex flex-col gap-1">
              <LegendBody legend={row.legend} />
            </div>
          ) : null}
          {row.origin ? (
            <div data-origin className="text-2xs text-muted-foreground">
              {row.origin}
            </div>
          ) : null}
        </div>
      )}
    </li>
  )
}
