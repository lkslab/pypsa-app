/**
 * The React view `plotDirective` renders through (attached in
 * `doc/plot-node.ts` via `ReactNodeViewRenderer`): a chart from the plot
 * registry, framed by `ChartFrame`. Node attrs are the frame's own
 * overrides; the plot registry's `frame_defaults` backs whatever an override
 * leaves blank. Theme flips ride `EChart`'s own re-init — nothing here reacts
 * to the theme itself.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import { EChart, type ECharts } from "@/components/chart"
import { useNetwork, usePlotKinds } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { bindPlotOption } from "./bind-option"
import { ChartPill } from "./ChartPill"
import { chartHeight, type WidthClass } from "./chart-heights"
import { ChartFrame, type ChartFrameAttrs, type ChartFrameDefaults } from "./ChartFrame"
import { ROW_NAME } from "./doc/row-node"
import { usePlotRender } from "./plot-render"

/** Mirrors the row-stacking breakpoint in `index.css`
 * (`.report-doc .ProseMirror [data-type="rowContainer"]`), the point below
 * which a row's children stack in source order instead of splitting the
 * width. */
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

interface PlotAttrs {
  kind: string | null
  network: string | null
  width: string | null
  title: string | null
  subtitle: string | null
  caption: string | null
  source: string | null
  params: Record<string, string>
}

export function PlotNodeView({
  node,
  editor,
  getPos,
  updateAttributes,
  deleteNode,
  selected,
}: ReactNodeViewProps) {
  const attrs = node.attrs as PlotAttrs
  const networkId = attrs.network ?? undefined

  const { data: network } = useNetwork(networkId)
  const { data: kindsData } = usePlotKinds()
  const { colorFor } = useCarrierColors(networkId)
  const stacked = useStacked()
  const [chart, setChart] = useState<ECharts | null>(null)

  // Width only comes from the node's own `width` attr when it sits inside a
  // row — a bare `::plot` at the top level always reads the column's full
  // width regardless of a stray attr left over from being moved out of one.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"
  const height = chartHeight(width, stacked)

  const render = usePlotRender({
    kind: attrs.kind ?? "",
    networkId: networkId ?? "",
    params: attrs.params ?? {},
  })

  const frame: ChartFrameAttrs = {
    title: attrs.title,
    subtitle: attrs.subtitle,
    caption: attrs.caption,
    source: attrs.source,
  }

  // Tiptap re-renders every position-tracked node view on each editor
  // update (typing anywhere in the document, not just this node), so
  // rebuilding the bound option inline in JSX would re-clone and re-colour
  // every chart's option on every keystroke. `bindPlotOption` only needs to
  // run again when the fetched data or the colour lookup actually changes.
  const boundOption = useMemo(
    () => (render.status === "ok" && render.data ? bindPlotOption(render.data.option, colorFor) : null),
    [render.status, render.data, colorFor],
  )

  const networkName = network?.name || network?.filename || "network"
  const frameDefaults = render.status === "ok" ? render.data?.frame_defaults : undefined
  const defaults: ChartFrameDefaults = frameDefaults
    ? {
        title: frameDefaults.title,
        subtitle: frameDefaults.subtitle,
        unit: frameDefaults.unit,
        source: frameDefaults.unit ? `${networkName} — ${frameDefaults.unit}` : networkName,
      }
    : {}

  const kindInfo = kindsData?.kinds.find((k) => k.name === attrs.kind)
  const pillTitle = frame.title ?? defaults.title ?? attrs.kind ?? "chart"

  // The params popover's chart field wants the last render's actual chart,
  // not a flash back to the static discovery default while a param edit's
  // new spec is in flight (a fresh spec means a fresh cache entry, so
  // `usePlotRender` reports "loading" again, not the previous data). Latched
  // in a ref, updated in place during render — the same "always track the
  // latest" pattern `use-report-doc.ts`'s `saveRef.current = save` uses —
  // rather than state, since this never needs to itself trigger a re-render.
  const lastChartRef = useRef<string | null>(null)
  if (render.status === "ok" && render.data?.chart) {
    lastChartRef.current = render.data.chart
  }

  // A cleared field writes "" (an input can't distinguish "clear" from "set
  // to empty"), but persisting that would 422 forever — a blank override
  // means something to no param — and would make the kind's own default
  // unreachable again. Drop the key instead, the same "clearing un-sets, it
  // never freezes at empty" convention `ChartFrame`'s fields use.
  const onParamChange = (name: string, value: string) => {
    const next = { ...(attrs.params ?? {}) }
    if (value === "") delete next[name]
    else next[name] = value
    updateAttributes({ params: next })
  }

  return (
    <NodeViewWrapper data-type="plotDirective" data-width={inRow ? width : undefined}>
      <div className="relative">
        {selected && editor.isEditable && (
          <ChartPill
            inRow={inRow}
            widthValue={width}
            onWidth={(w) => updateAttributes({ width: w })}
            actions={{
              kind: kindInfo,
              paramValues: attrs.params ?? {},
              onParamChange,
              effectiveChart: lastChartRef.current,
              chart,
              option: boundOption,
              title: pillTitle,
              onDelete: deleteNode,
            }}
          />
        )}
        <ChartFrame
          frame={frame}
          defaults={defaults}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={(patch) => updateAttributes(patch)}
        >
          {render.status === "loading" && (
            <div className="animate-pulse rounded-md bg-muted" style={{ height }} />
          )}
          {render.status === "error" && (
            <div
              className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
              style={{ height }}
            >
              {render.error}
            </div>
          )}
          {render.status === "ok" && boundOption && (
            <div style={{ height }}>
              <EChart option={boundOption} onInit={setChart} />
            </div>
          )}
        </ChartFrame>
      </div>
    </NodeViewWrapper>
  )
}
