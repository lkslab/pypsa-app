/** The view `chartDirective` renders through: an inline chart definition in a `ChartFrame`, with the pill's Edit-directive popover. */
import { useMemo, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { ECharts } from "@/components/chart"
import {
  AdjustPrompt,
  ChartFrame,
  ChartPill,
  ChartView,
  definitionFromAttrs,
  WIDTH_CLASSES,
  type WidthClass,
} from "@/features/charts"
import { requestChatMessage } from "@/features/assistant"
import { MapActions } from "@/features/map"
import type { ChartRenderResponse } from "@/lib/api/types"
import {
  chartAttrsFromLine,
  chartLine,
  chartOrdinal,
  chartLineAttrs,
  chartNodeAttrs,
  type ChartDirectiveOptions,
} from "./doc/chart-node"
import { ROW_NAME } from "./doc/row-node"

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
  const { projectId, getReportName, getReportSlug } = extension.options as ChartDirectiveOptions
  const {
    source,
    form,
    networks,
    files,
    query,
    facet,
    fold,
    marks,
    style,
    echarts,
    title,
    subtitle,
    caption,
    credit,
    width: rawWidth,
  } = attrs
  const { definition, problem, frame } = useMemo(
    () =>
      definitionFromAttrs({
        source,
        form,
        networks,
        files,
        query,
        facet,
        fold,
        marks,
        style,
        echarts,
        title,
        subtitle,
        caption,
        credit,
        width: rawWidth,
      }),
    [
      source,
      form,
      networks,
      files,
      query,
      facet,
      fold,
      marks,
      style,
      echarts,
      title,
      subtitle,
      caption,
      credit,
      rawWidth,
    ],
  )
  const [chart, setChart] = useState<ECharts | null>(null)
  const [payload, setPayload] = useState<ChartRenderResponse | null>(null)

  // A bare chart at the top level always reads the column's full width, whatever
  // stray attr it kept from being moved out of a row.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass)
      ? (attrs.width as WidthClass)
      : "full"

  // From the raw attrs, so a query's JSON text (`1.0`) is shown as the author wrote it.
  const directive = chartLine(chartLineAttrs(node.attrs))

  const editDirective = (text: string) => {
    const parsed = chartAttrsFromLine(text)
    if (!parsed) return "not a ::chart{...} directive"
    const refusal = definitionFromAttrs(parsed).problem
    if (refusal) return refusal
    updateAttributes(chartNodeAttrs(parsed))
    return null
  }

  const networkNames = payload?.networks.map((n) => n.name).join(", ")
  const pillTitle = frame.title ?? payload?.title ?? "chart"
  const reportSlug = projectId ? getReportSlug?.() : undefined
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
              payload,
              title: frame.title ?? payload?.title ?? "chart",
              mapActions: (
                <MapActions
                  payload={payload}
                  title={frame.title ?? payload?.title ?? "chart"}
                  add={
                    projectId && getReportName
                      ? { projectId, caption: `Report ${getReportName() ?? ""}` }
                      : undefined
                  }
                />
              ),
              extra:
                projectId && reportSlug && pos !== undefined ? (
                  <AdjustPrompt
                    variant="icon"
                    title={pillTitle}
                    target={{
                      surface: "report",
                      report: reportSlug,
                      reportName: getReportName?.() ?? reportSlug,
                      chart: chartOrdinal(editor.state.doc, pos),
                    }}
                    onSend={(message) => requestChatMessage(projectId, message)}
                  />
                ) : undefined,
              edit: { onDelete: deleteNode, directive, onEditDirective: editDirective },
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={{
            title: payload?.title || null,
            credit: payload?.credit || networkNames || null,
          }}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {!failure ? (
            <ChartView
              projectId={projectId}
              definition={definition}
              onChart={(c, res) => {
                setChart(c)
                setPayload(res)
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
