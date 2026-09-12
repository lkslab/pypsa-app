/**
 * A figure.json chart artifact, rendered live in the chat: the agent's ECharts
 * option plus its data, bound with the app's theme and carrier colours. Fixed
 * to a chat-bubble size; fullscreen and Source reuse the same bound option.
 */
import { useMemo, useRef, useState } from "react"
import { Code2, Download, Maximize2 } from "lucide-react"
import type { ECharts } from "echarts"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { IconButton } from "@/components/icon-button"
import {
  bindFigure,
  downloadEChartPng,
  EChart,
  probeTooltip,
  type EChartsOption,
  type FigureSpec,
} from "@/components/chart"
import type { FigurePart } from "@/lib/api/client"
import { useFigureSpec, useReportFigureRenderFailure } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useFocusedNetworkId } from "@/stores/tabs"

/**
 * Every `${figure_id}:${error}` already reported this page load. Module-level
 * so a remount (a tab switch, a scroll virtualiser) doesn't re-post the same
 * failure (the session's event history already carries it once that
 * happens), while a *different* error on the same id (a replace that traded
 * one failure for another) still goes through, matching the server's own
 * dedup of exact repeats.
 */
const reportedFailures = new Set<string>()

export function FigureCard({ sessionId, part }: { sessionId: string; part: FigurePart }) {
  const { data, isLoading, error: loadError } = useFigureSpec(sessionId, part.figure_id)
  const spec = data as FigureSpec | undefined
  const networkId = useFocusedNetworkId()
  const { colorFor } = useCarrierColors(networkId)
  const reportFailure = useReportFigureRenderFailure(sessionId)
  const [broken, setBroken] = useState(false)
  const [fullscreen, setFullscreen] = useState(false)
  const [showSource, setShowSource] = useState(false)
  const chartRef = useRef<ECharts | null>(null)

  // Streaming re-renders useAgentTurn every ~100ms. Without this, a fresh
  // `bindFigure` object (structuredClone) on every one of those would give
  // EChart a new `option` identity and full-replace the chart each tick.
  // bindFigure also throws on a validator/client contract mismatch (an
  // unknown dataset id), and no error boundary covers the chat pane, so that
  // renders through the same "could not load" slot instead of white-screening it.
  const { option, bindError } = useMemo<{ option: EChartsOption | null; bindError: string | null }>(() => {
    if (!spec) return { option: null, bindError: null }
    try {
      return { option: bindFigure(spec, colorFor), bindError: null }
    } catch (err) {
      return { option: null, bindError: err instanceof Error ? err.message : String(err) }
    }
  }, [spec, colorFor])

  const failedToLoad = !!loadError || !!bindError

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
    const key = `${part.figure_id}:${failure}`
    if (!reportedFailures.has(key)) {
      reportedFailures.add(key)
      reportFailure.mutate({ figureId: part.figure_id, error: failure })
    }
  }

  const exportPng = () => {
    if (chartRef.current) downloadEChartPng(chartRef.current, part.name)
  }

  return (
    <Card size="sm" className="w-fit">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          {part.name}
          {broken && <Badge variant="destructive">Tooltip broken</Badge>}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="flex h-80 w-80 items-center justify-center">
          {isLoading ? (
            <Spinner />
          ) : failedToLoad ? (
            <span className="text-xs text-destructive">Could not load this figure.</span>
          ) : option ? (
            <EChart option={option} onInit={handleInit} onOptionSet={handleOptionSet} />
          ) : null}
        </div>
      </CardContent>
      <CardFooter className="flex items-center justify-between gap-2">
        {part.caption && (
          <span className="min-w-0 truncate text-xs text-muted-foreground">{part.caption}</span>
        )}
        <div className="ml-auto flex items-center gap-0.5">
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
        <DialogContent className="flex h-[85vh] flex-col md:max-w-[85vw]">
          <DialogTitle>{part.name}</DialogTitle>
          <div className="min-h-0 flex-1">{fullscreen && option && <EChart option={option} />}</div>
        </DialogContent>
      </Dialog>

      <Dialog open={showSource} onOpenChange={setShowSource}>
        <DialogContent className="flex h-[85vh] flex-col md:max-w-[85vw]">
          <DialogTitle>{part.name} source</DialogTitle>
          <pre className="min-h-0 flex-1 overflow-auto rounded-md bg-muted p-3 text-xs">
            {spec ? JSON.stringify(spec.option, null, 2) : ""}
          </pre>
        </DialogContent>
      </Dialog>
    </Card>
  )
}
