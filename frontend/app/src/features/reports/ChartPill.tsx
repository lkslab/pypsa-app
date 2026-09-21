/**
 * The floating pill above a selected chart node: the row-width segmented
 * control (only inside a row — a full-column chart has no width to pick
 * between), a primary action (`ParamsPopover` for a plot node, a disabled
 * stand-in otherwise — `FigureNodeView` passes `kind: undefined` with its own
 * `disabledPrimary` label/hint to read "Regenerate" instead of the plot
 * node's "Parameters"), PNG export, Fullscreen and Delete. `PlotNodeView` and
 * `FigureNodeView` mount it only for a selected node in an editable document
 * and own every callback — this component is pure props in, the same seam
 * `MapPalette`/`MoreEditor` use.
 *
 * PNG and Fullscreen mirror `FigureCard`'s convention: export reads whatever
 * live instance is currently mounted (a no-op before the chart has rendered,
 * never a disabled button waiting on it), and Fullscreen mounts a *second*
 * `EChart` off the same bound option rather than reparenting the on-page one.
 */
import { useState } from "react"
import { Download, Maximize2, RefreshCw, SlidersHorizontal, Trash2 } from "lucide-react"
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
   * doesn't match a registered one — Parameters renders disabled. */
  kind: PlotKindInfo | undefined
  paramValues: Record<string, string>
  onParamChange: (name: string, value: string) => void
  /** The chart type the current render actually drew, from the last
   * `PlotRenderResponse` — the backend derives this when the directive
   * carries no `chart` override, so it can disagree with the field's own
   * static discovery default. Null while nothing has rendered yet. */
  effectiveChart: string | null
  /** The live instance backing the on-page render, null before it mounts or
   * while the frame shows a loading/error slot instead of a chart. */
  chart: ECharts | null
  /** The bound option, to mount Fullscreen's own second `EChart`. */
  option: EChartsOption | null
  /** Filename base for the PNG export and the fullscreen dialog's title. */
  title: string
  onDelete: () => void
  /** Overrides the disabled stand-in's label and tooltip hint shown when
   * `kind` is undefined — undefined keeps the plot node's plain "Parameters"
   * wording. The only caller today is `FigureNodeView`'s Regenerate action,
   * reading "regeneration arrives with the assistant tools" here until phase
   * 3 wires it up for real; widen this comment once a second one exists. */
  disabledPrimary?: { label: string; hint: string }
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
          values={actions.paramValues}
          onChange={actions.onParamChange}
          effectiveChart={actions.effectiveChart}
        />
      ) : actions.disabledPrimary ? (
        // Soft-disabled (`aria-disabled`, not the native attribute) — a
        // natively `disabled` button never receives a pointer event at all
        // (real browsers, and Base UI's tooltip trigger, both drop it), which
        // would make its hint permanently unreachable. `ChatToggle`
        // (`features/workspace/WorkspaceFrame.tsx`) is the existing case of
        // this same "disabled but still hoverable, for the tooltip" shape.
        <IconButton
          label={actions.disabledPrimary.label}
          hint={actions.disabledPrimary.hint}
          variant="ghost"
          size="icon-sm"
          className="cursor-not-allowed rounded-full opacity-50"
          aria-disabled
          onClick={() => {}}
        >
          <RefreshCw />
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

      {/* The on-page chart's own slot stays mounted underneath — fullscreen's
          dialog holds a second, viewport-height instance off the same option. */}
      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent className="flex h-[85vh] flex-col md:max-w-[85vw]">
          <DialogTitle>{actions.title}</DialogTitle>
          <div className="min-h-0 flex-1">
            {fullscreen && actions.option && <EChart option={actions.option} />}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  )
}
