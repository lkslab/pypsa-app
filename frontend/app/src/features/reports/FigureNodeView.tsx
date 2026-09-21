/**
 * The React view `figureDirective` renders through (attached in `doc/figure-node.ts` via
 * `ReactNodeViewRenderer`), a project figure bundle's `figure.json`, framed by the same
 * `ChartFrame` a plot node uses. Frame text comes only from the directive's own attrs, a
 * bundle's `meta.json` lands in phase 3, not yet, so there is no kind-style default to fold
 * in. The bundle names no network of its own yet either, so carrier colours fall back to
 * the hash palette (`useCarrierColors(undefined)`) rather than a network's real ones.
 * Regenerate stands in for Parameters, disabled until the assistant tools that would drive
 * it land.
 */
import { useMemo, useState, type ReactNode } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { ApiError } from "@/lib/api/client"
import { bindFigure, EChart, type ECharts, type EChartsOption, type FigureSpec } from "@/components/chart"
import { useProjectFigure } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { cn } from "@/lib/utils"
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

const REGENERATE_HINT = "regeneration arrives with the assistant tools"

/** The frame's error/empty slot, in either of its two tones, `error` for
 * something actually wrong (no id, no project, load failed), `muted` for the
 * merely-not-there 404 placeholder. */
function Placeholder({ height, tone, children }: { height: number; tone: "error" | "muted"; children: ReactNode }) {
  return (
    <div
      className={cn(
        "flex items-center justify-center rounded-md p-4 text-center text-sm",
        tone === "error"
          ? "border border-destructive/30 bg-destructive/5 text-destructive"
          : "border border-dashed border-border bg-muted/30 text-muted-foreground",
      )}
      style={{ height }}
    >
      {children}
    </div>
  )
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

  const { colorFor } = useCarrierColors(undefined)
  const stacked = useStacked()
  const [chart, setChart] = useState<ECharts | null>(null)

  // Width only comes from the node's own `width` attr when it sits inside a row, a bare
  // figure at the top level always reads the column's full width regardless of a stray
  // attr left over from being moved out of one.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"
  const height = chartHeight(width, stacked)

  const query = useProjectFigure(projectId, figureId)
  const spec = query.data as FigureSpec | undefined
  const notFound = query.isError && query.error instanceof ApiError && query.error.status === 404

  // `figure.json` is served verbatim, unvalidated until phase 3 writes (and validates) the
  // bundle for real. `bindFigure` can throw on a shape it doesn't recognize (an
  // unresolvable dataset id), the same failure mode `FigureCard.tsx` guards against for an
  // assistant-authored one. Caught here rather than left to escape the bare `useMemo`,
  // which would white-screen the whole tab instead of showing the frame's own error slot.
  const { option: boundOption, bindError } = useMemo<{ option: EChartsOption | null; bindError: string | null }>(
    () => {
      if (!spec) return { option: null, bindError: null }
      try {
        return { option: bindFigure(spec, colorFor), bindError: null }
      } catch (err) {
        return { option: null, bindError: err instanceof Error ? err.message : String(err) }
      }
    },
    [spec, colorFor],
  )
  const loadFailed = (query.isError && !notFound) || !!bindError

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
          {missingId && (
            <Placeholder height={height} tone="error">
              This figure names no id
            </Placeholder>
          )}
          {!missingId && missingProject && (
            <Placeholder height={height} tone="error">
              This figure has no project
            </Placeholder>
          )}
          {ready && query.isPending && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
          {ready && notFound && (
            <Placeholder height={height} tone="muted">
              This figure is unavailable.
            </Placeholder>
          )}
          {ready && loadFailed && (
            <Placeholder height={height} tone="error">
              Could not load this figure.
            </Placeholder>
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
