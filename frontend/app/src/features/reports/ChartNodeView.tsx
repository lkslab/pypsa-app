/** The view `chartDirective` renders through: an inline chart definition in a `ChartFrame`, with no edit action. */
import { useMemo, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { ECharts, EChartsOption } from "@/components/chart"
import { ChartView, parseChartAttrs, parseChartDirective } from "@/features/charts"
import type { ChartRenderResponse } from "@/lib/api/client"
import { formatAttrs } from "@/lib/directive-attrs"
import { ChartFrame } from "./ChartFrame"
import { ChartPill } from "./ChartPill"
import { WIDTH_CLASSES, type WidthClass } from "./chart-heights"
import type { ChartDirectiveOptions } from "./doc/chart-node"
import { ROW_NAME } from "./doc/row-node"

const CHART_ATTRS = ["source", "form", "networks", "query", "title", "subtitle", "caption", "credit", "width"] as const

type ChartAttrs = Record<string, string | null | undefined>

export function ChartNodeView({
  node,
  editor,
  extension,
  getPos,
  updateAttributes,
  deleteNode,
  selected,
}: ReactNodeViewProps) {
  const attrs = node.attrs as ChartAttrs
  const projectId = (extension.options as ChartDirectiveOptions).projectId
  const { definition, problem, frame } = useMemo(
    () => parseChartAttrs(attrs),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [attrs.source, attrs.form, attrs.networks, attrs.query, attrs.title, attrs.subtitle, attrs.caption, attrs.credit, attrs.width],
  )
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const [response, setResponse] = useState<ChartRenderResponse | undefined>()

  // A bare chart at the top level always reads the column's full width, whatever
  // stray attr it kept from being moved out of a row.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"

  // From the raw attrs, so a query's JSON text (`1.0`) is shown as the author wrote it.
  const directive = `::chart{${formatAttrs(
    Object.fromEntries(CHART_ATTRS.filter((key) => attrs[key]).map((key) => [key, attrs[key]!])),
  )}}`

  const editDirective = (text: string) => {
    const parsed = parseChartDirective(text)
    if (!parsed.ok) return parsed.problem
    updateAttributes(Object.fromEntries(CHART_ATTRS.map((key) => [key, parsed.attrs[key] ?? null])))
    return null
  }

  const networkNames = response?.networks.map((n) => n.name).join(", ")
  const failure = problem ?? (projectId ? null : "no project")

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
              title: frame.title ?? response?.title ?? "chart",
              data: response?.spec.data ?? null,
              edit: { onDelete: deleteNode, directive, onEditDirective: editDirective },
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={{ title: response?.title || null, credit: networkNames || null }}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {!failure ? (
            <ChartView
              projectId={projectId}
              definition={definition}
              onChart={(c, opt, res) => {
                setChart(c)
                setOption(opt)
                setResponse(res)
              }}
            />
          ) : (
            <div className="flex h-40 items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-sm text-destructive">
              This chart's definition is incomplete: {failure}
            </div>
          )}
        </ChartFrame>
      </div>
    </NodeViewWrapper>
  )
}
