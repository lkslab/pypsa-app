/**
 * The floating toolbar above a rendered chart, the row-width segmented control (only inside a row, a
 * full-column chart has no width to pick between), PNG and CSV export, Open on map (grid and geometry payloads), Fullscreen, surface-specific
 * `extra` buttons and Delete. `ChartNodeView` mounts it only for a selected node in an
 * editable document and `ChatChart` as a view-only bar; this component is pure props in, the
 * same seam `MapPalette`/`MoreEditor` use.
 *
 * `actions.edit` is the report-only bundle: Delete only renders when it's present, so a
 * read-only mount (a bare view-only action bar) gets Download, Open on map and Fullscreen only.
 * `actions.extra` is the surface-specific trailing slot, rendered between Fullscreen and
 * Delete.
 *
 * PNG export reads whatever live instance is currently mounted (a no-op before the chart has
 * rendered, never a disabled button waiting on it). CSV exports a table payload's rows; a
 * sankey, tree, graph or map has no table and shows no button. Fullscreen compiles the
 * payload again at the dialog's own size into a second `EChart`, rather than reparenting the
 * on-page one.
 */
import { useMemo, useState, type ReactNode } from "react"
import { Download, FileSpreadsheet, Maximize2, Pencil, Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { EChart, type ECharts } from "@/components/chart"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import type { ChartRenderResponse } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/lib/theme"
import { compileChart } from "./compilers"
import { OpenOnMap } from "./map/OpenOnMap"
import { isInputPayload } from "./map/scene"
import { downloadCsv, downloadEChartPng } from "./export"
import { useBoxSize } from "./slot-size"
import { chartStyle } from "./style"
import type { WidthClass } from "./width"

const ROW_WIDTHS: readonly WidthClass[] = ["1/3", "1/2", "2/3"]

/** The pill's root classes, shared with mounts that hold their own buttons
 * instead of this component (the code cell's run pill). */
export const CHART_PILL_ROOT_CLASSES =
  "absolute -top-9 right-0 z-10 flex items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10"

/** Hides a view-only pill until hover, focus or a coarse pointer reveals it, and pins it to
 *  its own frame's title row (`top-0`, overriding the report pill's `-top-9`) since chat has
 *  no chart above to float over. */
export const CHART_PILL_HOVER_REVEAL_CLASSES =
  "top-0 opacity-0 pointer-events-none group-hover/chart:opacity-100 group-hover/chart:pointer-events-auto group-focus-within/chart:opacity-100 group-focus-within/chart:pointer-events-auto pointer-coarse:opacity-100 pointer-coarse:pointer-events-auto"

export interface ChartPillActions {
  /** The live instance backing the on-page render, null before it mounts or
   * while the frame shows a loading/error slot instead of a chart. */
  chart: ECharts | null
  /** The rendered payload: what Fullscreen compiles again and what the CSV export reads. */
  payload: ChartRenderResponse | null
  /** Filename base for the exports and the fullscreen dialog's title. */
  title: string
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
  /** An input-layer toggle (grid or geometry payloads only), rendered right after Open on map. */
  mapToggle?: ReactNode
}

function EditDirective({
  directive,
  onSave,
}: {
  directive: string
  onSave: (directive: string) => string | null
}) {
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
      <PopoverTrigger
        render={<IconButton label="Edit directive" variant="ghost" size="icon-sm" shape="pill" />}
      >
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

function WidthControl({
  value,
  onChange,
}: {
  value: WidthClass
  onChange: (w: WidthClass) => void
}) {
  return (
    <div className="flex items-center gap-0.5" role="group" aria-label="Chart width">
      {ROW_WIDTHS.map((w) => (
        <button
          key={w}
          type="button"
          aria-pressed={value === w}
          className={cn(
            "rounded-full px-2 py-1 text-xs font-normal",
            value === w
              ? "bg-secondary text-secondary-foreground"
              : "text-muted-foreground hover:bg-muted",
          )}
          onClick={() => onChange(w)}
        >
          {w}
        </button>
      ))}
    </div>
  )
}

/** Fullscreen's own chart: the payload compiled at the dialog box's measured size, so there is no second layout pass. */
function FullscreenChart({ payload }: { payload: ChartRenderResponse }) {
  const isDark = useIsDark()
  const [ref, size] = useBoxSize()
  const { compiled, problem } = useMemo(() => {
    if (!size) return { compiled: null, problem: null }
    try {
      const style = chartStyle(payload, isDark)
      return {
        compiled: compileChart(payload, { width: size.width, height: size.height, isDark, style }),
        problem: null,
      }
    } catch (error) {
      return { compiled: null, problem: error instanceof Error ? error.message : String(error) }
    }
  }, [payload, size, isDark])

  return (
    <div ref={ref} className="h-full w-full">
      {compiled && <EChart option={compiled.option} afterRender={compiled.afterRender} />}
      {problem && (
        <div
          role="alert"
          className="flex h-full items-center justify-center text-sm text-destructive"
        >
          {problem}
        </div>
      )}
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
  const { edit, payload } = actions
  const table = payload?.data.kind === "table" ? payload.data : null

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

      {table && (
        <IconButton
          label="Download CSV"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          onClick={() => downloadCsv(table, actions.title)}
        >
          <FileSpreadsheet />
        </IconButton>
      )}

      {payload && isInputPayload(payload) && <OpenOnMap payload={payload} title={actions.title} />}
      {payload && isInputPayload(payload) && actions.mapToggle}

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
        <IconButton
          label="Delete"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          onClick={edit.onDelete}
        >
          <Trash2 />
        </IconButton>
      )}

      {/* The on-page chart's own slot stays mounted underneath; the dialog holds a second,
          dialog-sized instance compiled from the same payload. */}
      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent size="full" className="h-viewport-85">
          <DialogHeader>
            <DialogTitle>{actions.title}</DialogTitle>
          </DialogHeader>
          <div className="min-h-0 flex-1">
            {fullscreen && payload && <FullscreenChart payload={payload} />}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
