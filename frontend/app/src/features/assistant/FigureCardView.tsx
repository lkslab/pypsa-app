/**
 * A figure.json chart artifact rendered as a chat-sized card: the agent's
 * ECharts option plus its data, bound with the app's theme and carrier
 * colours, with fullscreen, PNG and Source actions over the same bound
 * option. Presentational: `FigureCard` fetches a session figure into it, the
 * Figures gallery hands it inline specs, and each decides what to do with a
 * render failure through `onRenderFailure`.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { Code2, Download, Maximize2 } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { IconButton } from "@/components/icon-button"
import {
  bindFigure,
  DEFAULT_FIGURE_HEIGHT,
  downloadEChartPng,
  EChart,
  probeTooltip,
  useContainerWidth,
  type BoundFigure,
  type ECharts,
  type FigureSpec,
  type FigureStyle,
} from "@/components/chart"

export function FigureCardView({
  name,
  caption,
  spec,
  isLoading = false,
  loadError = false,
  figureStyle,
  onRenderFailure,
}: {
  name: string
  caption?: string
  spec: FigureSpec | undefined
  isLoading?: boolean
  loadError?: boolean
  /** Carrier colours and display names, from the focused network's registry. */
  figureStyle: FigureStyle
  /**
   * The chart could not render: `bindFigure` threw on the spec, or the tooltip
   * probe threw once the option applied. Called with the error message; the
   * caller decides whether to post or show it. May fire more than once for
   * the same failure, so dedupe there.
   */
  onRenderFailure?: (error: string) => void
}) {
  const [broken, setBroken] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [fullscreen, setFullscreen] = useState(false)
  const [showSource, setShowSource] = useState(false)
  const chartRef = useRef<ECharts | null>(null)
  // The slot's width decides how many rows the legend below the chart
  // wraps into, so the figure is bound for it (and again for the wider
  // fullscreen dialog); the hook rounds it, so a resize rarely re-binds.
  const [slotRef, slotWidth] = useContainerWidth()
  const [dialogRef, dialogWidth] = useContainerWidth()

  // Streaming re-renders useAgentTurn every ~100ms. Without this, a fresh
  // `bindFigure` object (structuredClone) on every one of those would give
  // EChart a new `option` identity and full-replace the chart each tick.
  // bindFigure also throws on a validator/client contract mismatch (an
  // unknown dataset id), and no error boundary covers the chat pane, so that
  // renders through the same "could not load" slot instead of white-screening it.
  const { bound, bindError } = useMemo<{ bound: BoundFigure | null; bindError: string | null }>(() => {
    if (!spec) return { bound: null, bindError: null }
    try {
      return { bound: bindFigure(spec, figureStyle, { width: slotWidth }), bindError: null }
    } catch (err) {
      return { bound: null, bindError: err instanceof Error ? err.message : String(err) }
    }
  }, [spec, figureStyle, slotWidth])
  const option = bound?.option ?? null
  const maps = bound?.maps
  const height = bound?.height ?? DEFAULT_FIGURE_HEIGHT
  const fullscreenOption = useMemo<BoundFigure["option"] | null>(() => {
    if (!spec || !fullscreen || bindError) return null
    try {
      return bindFigure(spec, figureStyle, { width: dialogWidth }).option
    } catch {
      return null
    }
  }, [spec, figureStyle, fullscreen, bindError, dialogWidth])

  const failedToLoad = loadError || !!bindError

  useEffect(() => {
    if (bindError) onRenderFailure?.(bindError)
  }, [bindError, onRenderFailure])

  // A new option gets a fresh chance; the slot below swaps back to the chart.
  useEffect(() => {
    setRenderError(null)
  }, [option])

  /** ECharts refused the option outright (a cyclic sankey): the chart never drew. */
  const handleError = (error: string) => {
    setRenderError(error)
    onRenderFailure?.(error)
  }

  const handleInit = (chart: ECharts | null) => {
    chartRef.current = chart
  }

  /**
   * Fires after each `setOption` actually applies, never from `onInit`,
   * before which ECharts' own `dispatchAction` silently no-ops, which would
   * make every probe read as healthy. `option` only changes identity when a
   * new spec binds (initial load or a stream replace under the same
   * figure_id), so this also re-probes on replace and clears a stale badge
   * before checking the new option, rather than carrying "broken" forever.
   */
  const handleOptionSet = (chart: ECharts) => {
    setBroken(false)
    const failure = probeTooltip(chart)
    if (!failure) return
    setBroken(true)
    onRenderFailure?.(failure)
  }

  const exportPng = () => {
    if (chartRef.current) downloadEChartPng(chartRef.current, name)
  }

  return (
    // The card takes the whole column (the chat's 720px, the gallery card's
    // strip) and never sizes itself from the caption's text; the chart slot
    // is as tall as the figure asked for, so a long category list or a
    // two-panel balance gets its room.
    <Card size="sm" className="w-full">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          {name}
          {broken && !failedToLoad && <Badge variant="destructive">Tooltip broken</Badge>}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div ref={slotRef} className="flex w-full items-center justify-center" style={{ height }}>
          {isLoading ? (
            <Spinner />
          ) : failedToLoad ? (
            <span className="text-xs text-destructive">Could not load this figure.</span>
          ) : renderError ? (
            <span className="text-xs text-destructive">Could not render this figure.</span>
          ) : option ? (
            <EChart
              option={option}
              maps={maps}
              onInit={handleInit}
              onOptionSet={handleOptionSet}
              onError={handleError}
            />
          ) : null}
        </div>
      </CardContent>
      <CardFooter className="flex items-center justify-between gap-2">
        {caption && <span className="min-w-0 truncate text-xs text-muted-foreground">{caption}</span>}
        <div className="ml-auto flex shrink-0 items-center gap-0.5">
          <IconButton label="Source" type="button" onClick={() => setShowSource(true)}>
            <Code2 />
          </IconButton>
          <IconButton label="Download PNG" type="button" onClick={exportPng}>
            <Download />
          </IconButton>
          <IconButton label="Fullscreen" type="button" onClick={() => setFullscreen(true)}>
            <Maximize2 />
          </IconButton>
        </div>
      </CardFooter>

      {/* One chart instance at a time. The card's own slot stays mounted so
          fullscreen's dialog holds the second, viewport-height instance. */}
      <Dialog open={fullscreen} onOpenChange={setFullscreen}>
        <DialogContent className="flex h-5/6 flex-col md:max-w-5/6">
          <DialogTitle>{name}</DialogTitle>
          <div ref={dialogRef} className="min-h-0 flex-1">
            {fullscreenOption && !renderError && <EChart option={fullscreenOption} maps={maps} />}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={showSource} onOpenChange={setShowSource}>
        <DialogContent className="flex h-5/6 flex-col md:max-w-5/6">
          <DialogTitle>{name} source</DialogTitle>
          <pre className="min-h-0 flex-1 overflow-auto rounded-md bg-muted p-3 text-xs">
            {spec ? JSON.stringify(spec.option, null, 2) : ""}
          </pre>
        </DialogContent>
      </Dialog>
    </Card>
  )
}
