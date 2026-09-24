/**
 * A `plot` or `custom-figure` part in a chat turn: the same `PlotChart`/`FigureChart` the
 * report page renders, mounted read-only (no frame editing, nothing ever selected), full
 * width and sized off its own aspect ratio rather than the report's row-height table. No
 * card, no border, so it reads as part of the chat rather than an attachment. `ChartPill`
 * floats above it in its view-only form (no `edit`, so no width control, no
 * Parameters/Regenerate, no Delete), hidden until hover, focus or a coarse pointer reveals
 * it, with Copy directive (the same copied/1500ms-reset behavior the old `ChartPartCard`
 * had) and `insertSlot` as its trailing actions. `insertSlot` is where a later task mounts
 * "Add to report"; nothing is passed yet.
 */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import type { ECharts, EChartsOption } from "@/components/chart"
import type { CustomFigurePart, PlotPart } from "@/lib/api/client"
import { copyToClipboard } from "@/lib/clipboard"
import { cn } from "@/lib/utils"
import { ChartPill, FigureChart, PlotChart } from "@/features/reports"

export function ChatChart({
  part,
  insertSlot,
}: {
  part: PlotPart | CustomFigurePart
  insertSlot?: ReactNode
}) {
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const [title, setTitle] = useState<string | null>(null)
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
          title: title ?? "chart",
          extra: (
            <>
              <IconButton label={copied ? "Copied" : "Copy directive"} type="button" onClick={copyDirective}>
                {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
              </IconButton>
              {insertSlot}
            </>
          ),
        }}
        className={cn(
          "opacity-0 pointer-events-none",
          "group-hover/chart:opacity-100 group-hover/chart:pointer-events-auto",
          "group-focus-within/chart:opacity-100 group-focus-within/chart:pointer-events-auto",
          "pointer-coarse:opacity-100 pointer-coarse:pointer-events-auto",
        )}
      />
      {part.type === "plot" ? (
        <PlotChart
          kind={part.kind}
          networkId={part.network_id}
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
      ) : (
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
      )}
    </div>
  )
}
