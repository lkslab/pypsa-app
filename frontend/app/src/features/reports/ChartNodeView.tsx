/**
 * The React view `chartDirective` renders through (attached in `doc/chart-node.ts`):
 * a stored chart drawn live by `ChartView` inside the same `ChartFrame` a plot gets.
 * Node attrs are the frame's own overrides; the chart's stored title and its networks'
 * names back whatever an override leaves blank. A directive naming no id never reaches
 * `ChartView`. The pill carries width (in a row), PNG export, Fullscreen and Delete, and no
 * edit action: a chart changes by asking the assistant for another.
 */
import { useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { ECharts, EChartsOption } from "@/components/chart"
import { ChartView, useChart } from "@/features/charts"
import { ChartFrame, type ChartFrameAttrs } from "./ChartFrame"
import { ChartPill } from "./ChartPill"
import { WIDTH_CLASSES, type WidthClass } from "./chart-heights"
import { ROW_NAME } from "./doc/row-node"

interface ChartAttrs {
  id: string | null
  width: string | null
  title: string | null
  subtitle: string | null
  caption: string | null
  source: string | null
}

export function ChartNodeView({ node, editor, getPos, updateAttributes, deleteNode, selected }: ReactNodeViewProps) {
  const attrs = node.attrs as ChartAttrs
  const chartId = attrs.id ?? undefined
  const { data } = useChart(chartId)
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)

  // A bare chart at the top level always reads the column's full width, whatever
  // stray attr it kept from being moved out of a row.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"

  const frame: ChartFrameAttrs = {
    title: attrs.title,
    subtitle: attrs.subtitle,
    caption: attrs.caption,
    source: attrs.source,
  }
  const meta = data?.meta as { title?: unknown; subtitle?: unknown; caption?: unknown; source?: unknown } | undefined
  const text = (value: unknown) => (typeof value === "string" && value ? value : null)
  const networkNames = data?.networks.map((n) => n.name).join(", ")

  return (
    <NodeViewWrapper data-type="chartDirective" data-width={inRow ? width : undefined}>
      <div className="relative">
        {selected && editor.isEditable && (
          <ChartPill
            inRow={inRow}
            widthValue={width}
            onWidth={(w) => updateAttributes({ width: w })}
            actions={{
              chart,
              option,
              title: frame.title ?? text(meta?.title) ?? "chart",
              edit: {
                kind: undefined,
                noPrimary: true,
                paramValues: {},
                onParamChange: () => {},
                effectiveChart: null,
                onDelete: deleteNode,
              },
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={{
            title: text(meta?.title),
            subtitle: text(meta?.subtitle),
            caption: text(meta?.caption),
            source: text(meta?.source) ?? (networkNames || null),
          }}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {chartId ? (
            <ChartView
              chartId={chartId}
              onChart={(c, opt) => {
                setChart(c)
                setOption(opt)
              }}
            />
          ) : (
            <div className="flex h-40 items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
              This chart names no id
            </div>
          )}
        </ChartFrame>
      </div>
    </NodeViewWrapper>
  )
}
