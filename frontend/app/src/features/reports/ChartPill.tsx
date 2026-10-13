/**
 * The floating pill above a chart, the row-width segmented control (only inside a row, a
 * full-column chart has no width to pick between), PNG and CSV export, Fullscreen, surface-specific
 * `extra` buttons and Delete. `ChartNodeView` mounts it only for a selected node in an
 * editable document and `ChatChart` as a view-only bar; this component is pure props in, the
 * same seam `MapPalette`/`MoreEditor` use. The editable pill also edits the node's directive in place.
 *
 * `actions.edit` is the report-only bundle: Delete only renders when it's present, so a
 * read-only mount (a bare view-only action bar) gets Download and Fullscreen only.
 * `actions.extra` is the surface-specific trailing slot, rendered between Fullscreen and
 * Delete.
 *
 * PNG export reads whatever live instance is currently mounted (a no-op before the chart has
 * rendered, never a disabled button waiting on it), and Fullscreen mounts a *second* `EChart`
 * off the same bound option rather than reparenting the on-page one.
 */
import { useState, type ReactNode } from "react"
import { Download, FileSpreadsheet, Maximize2, Pencil, Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { downloadCsv, downloadEChartPng, EChart, type ECharts, type EChartsOption } from "@/components/chart"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { cn } from "@/lib/utils"
import type { WidthClass } from "./chart-heights"

const ROW_WIDTHS: readonly WidthClass[] = ["1/3", "1/2", "2/3"]

/** The pill's root classes, shared with view-only mounts outside a report
 * (e.g. the chat's session-figure pill) that hold their own buttons instead
 * of this component. */
export const CHART_PILL_ROOT_CLASSES =
  "absolute -top-9 right-0 z-10 flex items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10"

/** Hides a view-only pill until hover, focus or a coarse pointer reveals it, and pins it to
 *  its own frame's title row (`top-0`, overriding the report pill's `-top-9`) since chat has
 *  no chart above to float over. Shared by `ChatChart` and `ChatMessage`'s session-figure pill. */
export const CHART_PILL_HOVER_REVEAL_CLASSES =
  "top-0 opacity-0 pointer-events-none group-hover/chart:opacity-100 group-hover/chart:pointer-events-auto group-focus-within/chart:opacity-100 group-focus-within/chart:pointer-events-auto pointer-coarse:opacity-100 pointer-coarse:pointer-events-auto"

export interface ChartPillActions {
  /** The live instance backing the on-page render, null before it mounts or
   * while the frame shows a loading/error slot instead of a chart. */
  chart: ECharts | null
  /** The bound option, to mount Fullscreen's own second `EChart`. */
  option: EChartsOption | null
  /** Filename base for the PNG export and the fullscreen dialog's title. */
  title: string
  /** The spec's data table for the CSV export; the button hides when null. */
  data?: { columns: string[]; rows: (string | number | null)[][] } | null
  /** Report-only actions. Absent for a view-only mount, which renders no Delete. */
  edit?: {
    onDelete: () => void
    /** The node's current directive line, edited in a popover. */
    directive?: string
    /** Applies an edited directive; returns the problem when it is refused, null once applied. */
    onEditDirective?: (directive: string) => string | null
  }
  /** Trailing surface-specific buttons, rendered between Fullscreen and Delete (chat). */
  extra?: ReactNode
}

function EditDirective({ directive, onSave }: { directive: string; onSave: (directive: string) => string | null }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState(directive)
  const [error, setError] = useState<string | null>(null)

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) {
          setText(directive)
          setError(null)
        }
      }}
    >
      <PopoverTrigger render={<IconButton label="Edit directive" variant="ghost" size="icon-sm" shape="pill" />}>
        <Pencil />
      </PopoverTrigger>
      <PopoverContent className="w-96 gap-2">
        <Textarea
          aria-label="Chart directive"
          value={text}
          onChange={(e) => setText(e.target.value)}
          className="min-h-32 font-mono text-xs"
        />
        {error && (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        )}
        <div className="flex justify-end">
          <Button
            size="sm"
            onClick={() => {
              const problem = onSave(text)
              setError(problem)
              if (!problem) setOpen(false)
            }}
          >
            Save
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}

function WidthControl({ value, onChange }: { value: WidthClass; onChange: (w: WidthClass) => void }) {
  return (
    <div className="flex items-center gap-0.5" role="group" aria-label="Chart width">
      {ROW_WIDTHS.map((w) => (
        <button
          key={w}
          type="button"
          aria-pressed={value === w}
          className={cn(
            "rounded-full px-2 py-1 text-xs font-normal",
            value === w ? "bg-secondary text-secondary-foreground" : "text-muted-foreground hover:bg-muted",
          )}
          onClick={() => onChange(w)}
        >
          {w}
        </button>
      ))}
    </div>
  )
}

export function ChartPill({
  inRow,
  widthValue,
  onWidth,
  actions,
  className,
}: {
  inRow: boolean
  widthValue: WidthClass
  onWidth: (w: WidthClass) => void
  actions: ChartPillActions
  className?: string
}) {
  const [fullscreen, setFullscreen] = useState(false)
  const { edit } = actions

  return (
    <div className={cn(CHART_PILL_ROOT_CLASSES, className)}>
      {inRow && (
        <>
          <WidthControl value={widthValue} onChange={onWidth} />
          <div className="h-4 w-px bg-border" />
        </>
      )}

      <IconButton
        label="Download PNG"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        onClick={() => {
          if (actions.chart) downloadEChartPng(actions.chart, actions.title)
        }}
      >
        <Download />
      </IconButton>

      {actions.data && (
        <IconButton
          label="Download CSV"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          onClick={() => downloadCsv(actions.data!, actions.title)}
        >
          <FileSpreadsheet />
        </IconButton>
      )}

      <IconButton
        label="Fullscreen"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        onClick={() => setFullscreen(true)}
      >
        <Maximize2 />
      </IconButton>

      {actions.extra}

      {edit?.directive !== undefined && edit.onEditDirective && (
        <EditDirective directive={edit.directive} onSave={edit.onEditDirective} />
      )}

      {edit && (
        <IconButton label="Delete" variant="ghost" size="icon-sm" shape="pill" onClick={edit.onDelete}>
          <Trash2 />
        </IconButton>
      )}

      {/* The on-page chart's own slot stays mounted underneath, fullscreen's
          dialog holds a second, viewport-height instance off the same option. */}
      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent size="full" className="h-viewport-85">
          <DialogHeader>
            <DialogTitle>{actions.title}</DialogTitle>
          </DialogHeader>
          <div className="min-h-0 flex-1">
            {fullscreen && actions.option && <EChart option={actions.option} />}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
