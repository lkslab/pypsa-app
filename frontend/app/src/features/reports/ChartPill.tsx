/**
 * The floating pill above a selected chart node, the row-width segmented control (only
 * inside a row, a full-column chart has no width to pick between), a primary action
 * (`ParamsPopover` for a plot node, Regenerate for a figure node, or a disabled stand-in when
 * neither applies, which is what `FigureNodeView` gets when it passes `kind: undefined` with
 * its own `regenerate` action), PNG export, Fullscreen and Delete. `PlotNodeView` and
 * `FigureNodeView` mount it only for a selected node in an editable document and own every
 * callback, this component is pure props in, the same seam `MapPalette`/`MoreEditor` use.
 *
 * PNG export reads whatever live instance is currently mounted (a no-op before the chart has
 * rendered, never a disabled button waiting on it), and Fullscreen mounts a *second* `EChart`
 * off the same bound option rather than reparenting the on-page one.
 */
import { useState } from "react"
import { Download, Loader2, Maximize2, RefreshCw, SlidersHorizontal, Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { downloadEChartPng, EChart, type ECharts, type EChartsOption } from "@/components/chart"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import type { PlotKindInfo } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { ParamsPopover } from "./ParamsPopover"
import type { WidthClass } from "./chart-heights"

const ROW_WIDTHS: readonly WidthClass[] = ["1/3", "1/2", "2/3"]

export interface ChartPillActions {
  /** Undefined while `/plots/kinds` hasn't resolved yet, or the node's `kind`
   * doesn't match a registered one, Parameters renders disabled. */
  kind: PlotKindInfo | undefined
  /** The full plot registry, for the popover's Kind select. Only read when
   * `kind` is set, so `FigureNodeView` (always `kind: undefined`) never
   * needs to supply it. */
  kinds?: PlotKindInfo[]
  paramValues: Record<string, string>
  onParamChange: (name: string, value: string) => void
  /** The chart type the current render actually drew, from the last
   * `PlotRenderResponse`. The backend derives this when the directive
   * carries no `chart` override, so it can disagree with the field's own
   * static discovery default. Null while nothing has rendered yet. */
  effectiveChart: string | null
  /** The directive's own network id and the project's network list, for the
   * popover's Network select. Same undefined-for-figures carve-out as `kinds`. */
  network?: string | null
  networks?: { id: string; name?: string | null }[]
  onKindChange?: (name: string) => void
  onNetworkChange?: (id: string) => void
  /** Seeds the popover open on mount, for a freshly-inserted chart. */
  defaultOpen?: boolean
  /** The live instance backing the on-page render, null before it mounts or
   * while the frame shows a loading/error slot instead of a chart. */
  chart: ECharts | null
  /** The bound option, to mount Fullscreen's own second `EChart`. */
  option: EChartsOption | null
  /** Filename base for the PNG export and the fullscreen dialog's title. */
  title: string
  onDelete: () => void
  /** The primary action shown in place of Parameters when `kind` is undefined, `FigureNodeView`'s
   * Regenerate. `run` queues the task, `pending` keeps the button busy (a spinner, no repeat
   * clicks) until it settles. `disabled` is the directive-level reason it can't run at all yet (no
   * id, no project), a plain disabled Regenerate rather than a spinner or a fall-back to the plot
   * node's Parameters wording. Undefined falls back to a plain disabled Parameters button, a node
   * kind that resolves to neither a registered kind nor a figure. */
  regenerate?: { run: () => void; pending: boolean; disabled?: boolean }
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
}: {
  inRow: boolean
  widthValue: WidthClass
  onWidth: (w: WidthClass) => void
  actions: ChartPillActions
}) {
  const [fullscreen, setFullscreen] = useState(false)

  return (
    <div className="absolute -top-9 right-0 z-10 flex items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10">
      {inRow && (
        <>
          <WidthControl value={widthValue} onChange={onWidth} />
          <div className="h-4 w-px bg-border" />
        </>
      )}

      {actions.kind ? (
        <ParamsPopover
          kind={actions.kind}
          kinds={actions.kinds ?? []}
          network={actions.network ?? null}
          networks={actions.networks ?? []}
          values={actions.paramValues}
          onChange={actions.onParamChange}
          onKindChange={actions.onKindChange ?? (() => {})}
          onNetworkChange={actions.onNetworkChange ?? (() => {})}
          effectiveChart={actions.effectiveChart}
          defaultOpen={actions.defaultOpen}
        />
      ) : actions.regenerate ? (
        <IconButton
          label="Regenerate"
          variant="ghost"
          size="icon-sm"
          className="rounded-full"
          disabled={actions.regenerate.pending || actions.regenerate.disabled}
          onClick={actions.regenerate.run}
        >
          {actions.regenerate.pending ? <Loader2 className="animate-spin" /> : <RefreshCw />}
        </IconButton>
      ) : (
        <IconButton label="Parameters" variant="ghost" size="icon-sm" className="rounded-full" disabled>
          <SlidersHorizontal />
        </IconButton>
      )}

      <IconButton
        label="Download PNG"
        variant="ghost"
        size="icon-sm"
        className="rounded-full"
        onClick={() => {
          if (actions.chart) downloadEChartPng(actions.chart, actions.title)
        }}
      >
        <Download />
      </IconButton>

      <IconButton
        label="Fullscreen"
        variant="ghost"
        size="icon-sm"
        className="rounded-full"
        onClick={() => setFullscreen(true)}
      >
        <Maximize2 />
      </IconButton>

      <IconButton label="Delete" variant="ghost" size="icon-sm" className="rounded-full" onClick={actions.onDelete}>
        <Trash2 />
      </IconButton>

      {/* The on-page chart's own slot stays mounted underneath, fullscreen's
          dialog holds a second, viewport-height instance off the same option. */}
      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent className="flex h-viewport-85 flex-col md:max-w-viewport-85">
          <DialogTitle>{actions.title}</DialogTitle>
          <div className="min-h-0 flex-1">
            {fullscreen && actions.option && <EChart option={actions.option} />}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
