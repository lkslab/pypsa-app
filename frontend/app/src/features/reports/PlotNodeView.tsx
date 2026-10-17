/**
 * The React view `plotDirective` renders through (attached in
 * `doc/plot-node.ts` via `ReactNodeViewRenderer`), a thin Tiptap wrapper over
 * `PlotChart`: node attrs become its props, its own `onFrameChange` writes
 * back through `updateAttributes`, and its `onChart` callback feeds the pill
 * (PNG export, Fullscreen, the params popover's "last known chart type").
 * Node attrs are the frame's own overrides, the plot registry's
 * `frame_defaults` backs whatever an override leaves blank, both folded
 * inside `PlotChart` itself. Theme flips ride `EChart`'s own re-init,
 * nothing here reacts to the theme itself.
 *
 * The pill's popover also owns Kind and Network, so `onKindChange`/
 * `onNetworkChange` write straight to node attrs the same way `onParamChange`
 * does; picking a kind resets `params` to `{}` in the same `updateAttributes`
 * call, since a param name means something kind-specific (or nothing) to
 * another kind. The project's own network list comes from
 * `useProjectNetworks(activeProjectId)`, read once per render rather than
 * reactively, the same non-reactive read `useTabStore.getState()` gives any
 * one-off lookup.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react"
import type { ECharts, EChartsOption } from "@/components/chart"
import type { PlotRender } from "@/lib/api/client"
import { usePlotKinds, useProjectNetworks } from "@/lib/api/queries"
import { useTabStore } from "@/stores/tabs"
import { PlotChart } from "./PlotChart"
import { ChartPill } from "./ChartPill"
import { WIDTH_CLASSES, type WidthClass } from "./chart-heights"
import type { ChartFrameAttrs } from "./ChartFrame"
import { ROW_NAME } from "./doc/row-node"
import { useStacked } from "./use-stacked"

interface PlotAttrs {
  kind: string | null
  network: string | null
  width: string | null
  title: string | null
  subtitle: string | null
  caption: string | null
  source: string | null
  params: Record<string, string>
  fresh: boolean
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
  const network = attrs.network ?? ""

  const { data: kindsData } = usePlotKinds()
  const projectId = useTabStore.getState().activeProjectId
  const { data: listing } = useProjectNetworks(projectId ?? undefined)
  const stacked = useStacked()
  const [chart, setChart] = useState<ECharts | null>(null)
  const [option, setOption] = useState<EChartsOption | null>(null)
  const [lastData, setLastData] = useState<PlotRender | undefined>(undefined)

  // The params popover's chart field wants the last render's actual chart,
  // not a flash back to the static discovery default while a param edit's
  // new spec is in flight (a fresh spec means a fresh cache entry, so
  // `usePlotRender` reports loading again, not the previous data). Latched
  // in a ref rather than state, since this never needs to itself trigger a
  // re-render.
  const lastChartRef = useRef<string | null>(null)
  const onChart = useCallback(
    (c: ECharts | null, opt: EChartsOption | null, data: PlotRender | undefined) => {
      setChart(c)
      setOption(opt)
      if (data?.chart) lastChartRef.current = data.chart
      setLastData(data)
    },
    [],
  )

  // Width only comes from the node's own `width` attr when it sits inside a
  // row, a bare `::plot` at the top level always reads the column's full
  // width regardless of a stray attr left over from being moved out of one.
  const pos = getPos()
  const inRow = pos !== undefined && editor.state.doc.resolve(pos).parent.type.name === ROW_NAME
  const width: WidthClass =
    inRow && WIDTH_CLASSES.includes(attrs.width as WidthClass) ? (attrs.width as WidthClass) : "full"

  const frame: ChartFrameAttrs = {
    title: attrs.title,
    subtitle: attrs.subtitle,
    caption: attrs.caption,
    // The directive attr stays `source`; ChartFrame's field is `credit`.
    credit: attrs.source,
  }

  const kindInfo = kindsData?.kinds.find((k) => k.name === attrs.kind)
  const pillTitle = frame.title ?? lastData?.frame_defaults?.title ?? attrs.kind ?? "chart"

  // A cleared field writes "" (an input can't distinguish clearing from setting it to
  // empty), but persisting that would 422 forever, a blank override means something to no
  // param, and would make the kind's own default unreachable again. Drop the key instead,
  // the same convention `ChartFrame`'s fields use, clearing un-sets rather than freezing at
  // empty.
  const onParamChange = (name: string, value: string) => {
    const next = { ...(attrs.params ?? {}) }
    if (value === "") delete next[name]
    else next[name] = value
    updateAttributes({ params: next })
  }

  // Params are kind-specific, a param name one kind uses can mean something
  // else (or nothing) to another, so switching kind always starts the new
  // kind's params blank rather than carrying the old kind's values over.
  // Both attrs land in the same `updateAttributes` call, one transaction.
  const onKindChange = (kindName: string) => {
    updateAttributes({ kind: kindName, params: {} })
  }
  const onNetworkChange = (id: string) => {
    updateAttributes({ network: id })
  }

  // `fresh` seeds the pill's params popover open the instant the Chart slash item's node
  // lands selected. `ParamsPopover` only mounts (and only then latches its own open state,
  // see its `defaultOpen` comment) once `kindInfo` resolves, which can lag a beat behind
  // selection when the plot registry's discovery fetch is still in flight — the exact case a
  // freshly inserted chart in a session with a cold cache hits. Gating on `kindInfo` too
  // (not just `selected`) means this only clears `fresh` once the popover has actually had a
  // render to consume it, never before. Guarded on `attrs.fresh` itself rather than a ref: the
  // write only ever fires the one time the attr is actually true, and flipping it to `false`
  // here removes the only condition that could re-trigger it, so this can't loop.
  useEffect(() => {
    if (selected && kindInfo && attrs.fresh) {
      // Bypasses `updateAttributes`, which offers no way to mark the transaction
      // non-undoable or update-suppressing: going through it would let Ctrl+Z
      // revert just this flip instead of removing the node (`addToHistory: false`
      // keeps it out of prosemirror-history), and would re-fire `use-report-doc.ts`'s
      // `onUpdate` for a save with nothing new to persist (`preventUpdate: true` is
      // the meta Tiptap's own dispatch handler checks before emitting `update`).
      const clearPos = getPos()
      if (!editor.isDestroyed && clearPos !== undefined) {
        editor.view.dispatch(
          editor.state.tr
            .setNodeMarkup(clearPos, undefined, { ...node.attrs, fresh: false })
            .setMeta("addToHistory", false)
            .setMeta("preventUpdate", true),
        )
      }
    }
  }, [selected, kindInfo, attrs.fresh, editor, getPos, node])

  return (
    <NodeViewWrapper data-type="plotDirective" data-width={inRow ? width : undefined}>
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
                kind: kindInfo,
                kinds: kindsData?.kinds ?? [],
                paramValues: attrs.params ?? {},
                onParamChange,
                effectiveChart: lastChartRef.current,
                network: attrs.network,
                networks: (listing?.data ?? []).filter((n) => n.state === "ready").map((n) => ({ id: n.path, name: n.name })),
                onKindChange,
                onNetworkChange,
                defaultOpen: attrs.fresh,
                onDelete: deleteNode,
              },
            }}
          />
        )}
        <PlotChart
          kind={attrs.kind ?? ""}
          network={network}
          params={attrs.params ?? {}}
          frame={frame}
          width={width}
          stacked={stacked}
          selected={selected}
          editable={editor.isEditable}
          onFrameChange={({ credit, ...rest }) => updateAttributes(credit === undefined ? rest : { ...rest, source: credit })}
          onChart={onChart}
        />
      </div>
    </NodeViewWrapper>
  )
}
