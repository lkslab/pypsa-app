/**
 * The React view `figureDirective` renders through (attached in `doc/figure-node.ts` via
 * `ReactNodeViewRenderer`), a thin Tiptap wrapper over `FigureChart`: node attrs become its
 * props, its own `onFrameChange` writes back through `updateAttributes`, and its `onChart`
 * callback feeds the pill (PNG export, Fullscreen). The pill's Regenerate action queues
 * `POST .../regenerate` (`regenerateProjectFigure`), staying pending until the task settles, at
 * which point `FigureChart`'s own queries (invalidated by that call) refetch and re-render; a
 * bundle the app drew itself (`meta.regenerable` false, no script) keeps the action disabled. A
 * directive naming no id, or mounted with no project in context (`ReportProjectContext`), never
 * reaches `FigureChart` at all, both are directive/context problems `FigureChart` itself has no
 * way to diagnose.
 */
import { useCallback, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { useMutation } from "@tanstack/react-query"
import type { ECharts, EChartsOption } from "@/components/chart"
import { regenerateProjectFigure, showApiError, useProjectFigureMeta } from "@/lib/api/queries"
import { FigureChart, Placeholder } from "./FigureChart"
import { ChartPill } from "./ChartPill"
import { chartHeight, WIDTH_CLASSES, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs } from "./ChartFrame"
import { ROW_NAME } from "./doc/row-node"
import { useReportProjectId } from "./report-context"
import { useStacked } from "./use-stacked"

interface FigureAttrs {
  id: string | null
  width: string | null
  title: string | null
  subtitle: string | null
  caption: string | null
  source: string | null
}

export function FigureNodeView({ node, editor, getPos, updateAttributes, deleteNode, selected }: ReactNodeViewProps) {
  const attrs = node.attrs as FigureAttrs
  const figureId = attrs.id ?? undefined
  const projectId = useReportProjectId()
  const missingId = !figureId
  // Only meaningful once an id exists, a directive with neither leads with
  // the id message, the more actionable first thing to fix.
  const missingProject = !missingId && !projectId
  const ready = !missingId && !missingProject

  const stacked = useStacked()
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const onChart = useCallback((c: ECharts | null, opt: EChartsOption | null) => {
    setChart(c)
    setOption(opt)
  }, [])

  // Only ever invoked through the pill's `regenerate.run`, wired up below only once `ready`
  // and the bundle carries a script to rerun (an app-drawn chart does not).
  const regenerate = useMutation({
    mutationFn: async () => regenerateProjectFigure(projectId!, figureId!),
    onError: showApiError,
  })
  const { data: meta } = useProjectFigureMeta(ready ? projectId : undefined, ready ? figureId : undefined)
  const regenerable = ready && meta?.regenerable !== false

  // Width only comes from the node's own `width` attr when it sits inside a row, a bare
  // figure at the top level always reads the column's full width regardless of a stray
  // attr left over from being moved out of one.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"
  const height = chartHeight(width, stacked)

  const frame: ChartFrameAttrs = {
    title: attrs.title,
    subtitle: attrs.subtitle,
    caption: attrs.caption,
    // The directive attr stays `source`; ChartFrame's field is `credit`.
    credit: attrs.source,
  }
  // A Findings block writes `title=""` to keep the headline above the chart
  // from repeating inside the frame; the export filename and the fullscreen
  // title still need a name, so they fall back to the bundle's own.
  const pillTitle = frame.title || meta?.title || "figure"

  return (
    <NodeViewWrapper data-type="figureDirective" data-width={inRow ? width : undefined}>
      <div className="relative">
        {selected && editor.isEditable && (
          <ChartPill
            inRow={inRow}
            widthValue={width}
            onWidth={(w) => updateAttributes({ width: w })}
            actions={{
              chart,
              option,
              title: pillTitle,
              edit: {
                kind: undefined,
                paramValues: {},
                onParamChange: () => {},
                effectiveChart: null,
                onDelete: deleteNode,
                regenerate: regenerable
                  ? { run: () => regenerate.mutate(), pending: regenerate.isPending }
                  : { run: () => {}, pending: false, disabled: true },
              },
            }}
          />
        )}
        {!ready && (
          <ChartFrame
            frame={frame}
            defaults={{}}
            selected={selected}
            editable={editor.isEditable}
            onFrameChange={({ credit, ...rest }) => updateAttributes(credit === undefined ? rest : { ...rest, source: credit })}
          >
            {missingId && (
              <Placeholder height={height} tone="error">
                This figure names no id
              </Placeholder>
            )}
            {missingProject && (
              <Placeholder height={height} tone="error">
                This figure has no project
              </Placeholder>
            )}
          </ChartFrame>
        )}
        {ready && (
          <FigureChart
            projectId={projectId!}
            figureId={figureId!}
            frame={frame}
            width={width}
            stacked={stacked}
            selected={selected}
            editable={editor.isEditable}
            onFrameChange={({ credit, ...rest }) => updateAttributes(credit === undefined ? rest : { ...rest, source: credit })}
            onChart={onChart}
          />
        )}
      </div>
    </NodeViewWrapper>
  )
}
