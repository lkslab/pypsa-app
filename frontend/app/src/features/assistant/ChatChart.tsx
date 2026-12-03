/**
 * Renders a `chart` chat part with the same `ChartView` a report's `::chart` node uses,
 * read-only and full width. No card, no border, so it reads as part of the chat rather
 * than an attachment. `ChartPill` floats above it in view-only form (no width control,
 * no edit actions, no Delete), hidden until hover, focus or a coarse pointer reveals it,
 * with Copy directive and Add to report as trailing actions. The part's `title` frames
 * the canvas.
 */
import { useContext, useEffect, useRef, useState } from "react"
import { Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { ECharts } from "@/components/chart"
import {
  CHART_PILL_HOVER_REVEAL_CLASSES,
  AdjustPrompt,
  ChartPill,
  ChartView,
  chartDirective,
} from "@/features/charts"
import type { ChartPart, ChartRenderResponse } from "@/lib/api/types"
import { copyToClipboard } from "@/lib/clipboard"
import { MapActions } from "@/features/map"
import { AddToReportMenu } from "./AddToReportMenu"
import { ChatProjectContext } from "./chat-project"
import { requestChatMessage } from "./sessions"

export function ChatChart({ part }: { part: ChartPart }) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)
  const [copied, setCopied] = useState(false)
  const projectId = useContext(ChatProjectContext)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const directive = chartDirective(part.definition)
  const copyDirective = async () => {
    if (await copyToClipboard(directive, null)) {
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
          payload,
          title: part.title || "chart",
          mapActions: (
            <MapActions
              payload={payload}
              title={part.title || "chart"}
              add={{ projectId: part.project_id, caption: "Chat" }}
            />
          ),
          extra: (
            <>
              <IconButton
                label={copied ? "Copied" : "Copy directive"}
                type="button"
                onClick={copyDirective}
              >
                {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
              </IconButton>
              {projectId && part.chart_id && (
                <AdjustPrompt
                  variant="icon"
                  title={part.title || "chart"}
                  target={{ surface: "chat", chartId: part.chart_id }}
                  onSend={(message) => requestChatMessage(projectId, message)}
                />
              )}
              {projectId && <AddToReportMenu projectId={projectId} block={directive} />}
            </>
          ),
        }}
        className={CHART_PILL_HOVER_REVEAL_CLASSES}
      />
      {part.title && (
        <div className="mb-1 pr-24 text-sm font-medium text-foreground">{part.title}</div>
      )}
      <ChartView
        projectId={part.project_id}
        definition={part.definition}
        onChart={(c, res) => {
          setChart(c)
          setPayload(res)
        }}
      />
    </div>
  )
}
