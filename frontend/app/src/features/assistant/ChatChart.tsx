/**
 * Renders a `chart` chat part with the same `ChartView` a report's `::chart` node uses,
 * read-only and full width. No card, no border, so it reads as part of the chat rather
 * than an attachment. `ChartPill` floats above it in view-only form (no width control,
 * no edit actions, no Delete), hidden until hover, focus or a coarse pointer reveals it,
 * with Copy directive and Add to report as trailing actions. The part's `title` frames
 * the canvas.
 */
import { useEffect, useRef, useState } from "react"
import { Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { ECharts, EChartsOption } from "@/components/chart"
import type { ChartPart, ChartRenderResponse } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { ChartView } from "@/features/charts"
import { CHART_PILL_HOVER_REVEAL_CLASSES, ChartPill } from "@/features/reports"
import { AddToReportButton } from "./AddToReportButton"

export function ChatChart({ part }: { part: ChartPart }) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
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
          title: part.title || "chart",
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
    </div>
  )
}
