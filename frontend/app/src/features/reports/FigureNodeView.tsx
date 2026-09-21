/**
 * The React view `figureDirective` renders through (attached in
 * `doc/figure-node.ts` via `ReactNodeViewRenderer`): a project figure
 * bundle's `figure.json`, framed by the same `ChartFrame` a plot node uses.
 * Frame text comes only from the directive's own attrs — a bundle's
 * `meta.json` lands in phase 3, not yet, so there is no kind-style default to
 * fold in. The bundle names no network of its own yet either, so carrier
 * colours fall back to the hash palette (`useCarrierColors(undefined)`)
 * rather than a network's real ones. Regenerate stands in for Parameters,
 * disabled until the assistant tools that would drive it land.
 */
import { useEffect, useMemo, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { ApiError } from "@/lib/api/client"
import { bindFigure, EChart, type ECharts, type FigureSpec } from "@/components/chart"
import { useProjectFigure } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { ChartPill } from "./ChartPill"
import { chartHeight, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs } from "./ChartFrame"
import { ROW_NAME } from "./doc/row-node"
import { useReportProjectId } from "./report-context"

/** Mirrors the row-stacking breakpoint in `index.css` and `PlotNodeView`'s
 * own copy — see that file's doc comment for why this lives beside each
 * view rather than as a shared hook. */
const STACK_QUERY = "(max-width: 640px)"

function useStacked(): boolean {
  const [stacked, setStacked] = useState(() => window.matchMedia(STACK_QUERY).matches)
  useEffect(() => {
    const mql = window.matchMedia(STACK_QUERY)
    const onChange = () => setStacked(mql.matches)
    onChange()
    mql.addEventListener("change", onChange)
    return () => mql.removeEventListener("change", onChange)
  }, [])
  return stacked
}

const WIDTH_CLASSES: readonly WidthClass[] = ["2/3", "1/2", "1/3"]

interface FigureAttrs {
  id: string | null
  width: string | null
  title: string | null
  subtitle: string | null
  caption: string | null
  source: string | null
}

const REGENERATE_HINT = "regeneration arrives with the assistant tools"

export function FigureNodeView({ node, editor, getPos, updateAttributes, deleteNode, selected }: ReactNodeViewProps) {
  const attrs = node.attrs as FigureAttrs
  const figureId = attrs.id ?? undefined
  const projectId = useReportProjectId()

  const { colorFor } = useCarrierColors(undefined)
  const stacked = useStacked()
  const [chart, setChart] = useState<ECharts | null>(null)

  // Width only comes from the node's own `width` attr when it sits inside a
  // row — see `PlotNodeView`'s matching comment.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"
  const height = chartHeight(width, stacked)

  const query = useProjectFigure(projectId, figureId)
  const spec = query.data as FigureSpec | undefined
  const notFound = query.isError && query.error instanceof ApiError && query.error.status === 404

  const boundOption = useMemo(() => (spec ? bindFigure(spec, colorFor) : null), [spec, colorFor])

  const frame: ChartFrameAttrs = {
    title: attrs.title,
    subtitle: attrs.subtitle,
    caption: attrs.caption,
    source: attrs.source,
  }
  const pillTitle = frame.title ?? "figure"

  return (
    <NodeViewWrapper data-type="figureDirective" data-width={inRow ? width : undefined}>
      <div className="relative">
        {selected && editor.isEditable && (
          <ChartPill
            inRow={inRow}
            widthValue={width}
            onWidth={(w) => updateAttributes({ width: w })}
            actions={{
              kind: undefined,
              paramValues: {},
              onParamChange: () => {},
              effectiveChart: null,
              chart,
              option: boundOption,
              title: pillTitle,
              onDelete: deleteNode,
              disabledPrimary: { label: "Regenerate", hint: REGENERATE_HINT },
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={{}}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {!figureId && (
            <div
              className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
              style={{ height }}
            >
              This figure names no id
            </div>
          )}
          {figureId && query.isPending && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
          {figureId && notFound && (
            <div
              className="flex items-center justify-center rounded-md border border-dashed border-border bg-muted/30 p-4 text-center text-sm text-muted-foreground"
              style={{ height }}
            >
              This figure is unavailable.
            </div>
          )}
          {figureId && query.isError && !notFound && (
            <div
              className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
              style={{ height }}
            >
              Could not load this figure.
            </div>
          )}
          {boundOption && (
            <div style={{ height }}>
              <EChart option={boundOption} onInit={setChart} />
            </div>
          )}
        </ChartFrame>
      </div>
    </NodeViewWrapper>
  )
}
