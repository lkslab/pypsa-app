/**
 * Renders a `plot`, `custom-figure` or `chart` chat part with the same
 * `PlotChart`/`FigureChart`/`ChartView` the report page uses, read-only and full width,
 * sized off its own aspect ratio rather than the report's row-height table. No card, no
 * border, so it reads as part of the chat rather than an attachment. `ChartPill` floats
 * above it in view-only form (no width control, no Parameters/Regenerate, no Delete),
 * hidden until hover, focus or a coarse pointer reveals it, with Copy directive and Add
 * to report as trailing actions.
 */
import { useEffect, useRef, useState } from "react"
import { Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { ECharts, EChartsOption } from "@/components/chart"
import type { ChartPart, ChartRenderResponse, CustomFigurePart, PlotPart } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { ChartView } from "@/features/charts"
import { CHART_PILL_HOVER_REVEAL_CLASSES, ChartPill, FigureChart, PlotChart } from "@/features/reports"
import { AddToReportButton } from "./AddToReportButton"

export function ChatChart({ part }: { part: PlotPart | CustomFigurePart | ChartPart }) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const [title, setTitle] = useState<string | null>(null)
  const [response, setResponse] = useState<ChartRenderResponse | undefined>()
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const copyDirective = async () => {
    if (await copyToClipboard(part.directive, null)) {
      setCopied(true)
      clearTimeout(resetTimer.current)
      resetTimer.current = setTimeout(() => setCopied(false), 1500)
    }
  }

  return (
    <div className="group/chart relative w-full">
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={() => {}}
        actions={{
          chart,
          option,
          data: response?.spec.data ?? null,
          title: title ?? (part.type === "chart" ? part.title : null) ?? "chart",
          extra: (
            <>
              <IconButton label={copied ? "Copied" : "Copy directive"} type="button" onClick={copyDirective}>
                {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
              </IconButton>
              <AddToReportButton directive={part.directive} />
            </>
          ),
        }}
        className={CHART_PILL_HOVER_REVEAL_CLASSES}
      />
      {part.type === "plot" ? (
        <PlotChart
          kind={part.kind}
          network={part.network}
          // The registry's own directive attrs are always string-valued (the
          // same values a report's ::plot directive would parse them as), but
          // the schema types this generically since a bundle can carry any JSON.
          params={(part.params ?? {}) as Record<string, string>}
          frame={{}}
          width="full"
          stacked={false}
          selected={false}
          editable={false}
          sizing="aspect"
          onChart={(c, opt, data) => {
            setChart(c)
            setOption(opt)
            setTitle(data?.frame_defaults?.title ?? null)
          }}
        />
      ) : part.type === "custom-figure" ? (
        <FigureChart
          projectId={part.project_id}
          figureId={part.figure_id}
          frame={{}}
          width="full"
          stacked={false}
          selected={false}
          editable={false}
          sizing="aspect"
          onChart={(c, opt) => {
            setChart(c)
            setOption(opt)
          }}
        />
      ) : (
        <>
          {part.title && <div className="mb-1 pr-24 text-sm font-semibold text-foreground">{part.title}</div>}
          <ChartView
            projectId={part.project_id}
            definition={part.definition}
            onChart={(c, opt, res) => {
              setChart(c)
              setOption(opt)
              setResponse(res)
            }}
          />
        </>
      )}
    </div>
  )
}
