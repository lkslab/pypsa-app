/**
 * The map's hover card, floated near the pointer at the engine's hover
 * offset. A bus shows its signed per-carrier breakdown, an edge its
 * endpoints and source value. Owns its own placement: the card anchors at
 * pointer+12px and flips to the pointer's other side along whichever axis
 * would push it past its positioned parent's edge, measured against the
 * card's rendered size, so content-dependent height is accounted for.
 */
import { useLayoutEffect, useRef, useState } from "react"
import { CarrierSwatch } from "@/components/ComponentValue"
import type { MapGeoResponse } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import type { BusTable } from "../data/tables"
import { formatValue } from "../glyphs/format"
import { breakdown } from "../glyphs/glyphs"

const BREAKDOWN_CAP = 6
/** The card's distance from the pointer. */
const GAP_PX = 12

export type HoverTarget = { kind: "bus"; index: number } | { kind: "edge"; index: number }

/** The card's offset in its parent, flipped away from the pointer per axis where the card would overflow. */
function useFlipToFit(x: number, y: number, target: HoverTarget) {
  const ref = useRef<HTMLDivElement>(null)
  const [offset, setOffset] = useState({ left: 0, top: 0 })
  useLayoutEffect(() => {
    const card = ref.current
    const parent = card?.offsetParent
    if (!card || !parent) return
    const left =
      x + GAP_PX + card.offsetWidth > parent.clientWidth
        ? x - GAP_PX - card.offsetWidth
        : x + GAP_PX
    const top =
      y + GAP_PX + card.offsetHeight > parent.clientHeight
        ? y - GAP_PX - card.offsetHeight
        : y + GAP_PX
    setOffset({ left: Math.max(0, left), top: Math.max(0, top) })
  }, [x, y, target])
  return { ref, offset }
}

function BusCard({
  index,
  geo,
  busTable,
  unit,
  colorFor,
  nameFor,
}: {
  index: number
  geo: MapGeoResponse
  busTable: BusTable | undefined
  unit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
}) {
  const name = geo.locations.name[index]
  const bus = geo.locations.bus[index]
  const rows = busTable ? breakdown(busTable, bus).slice(0, BREAKDOWN_CAP) : []
  return (
    <>
      <div className="text-sm font-medium">{name}</div>
      {rows.length > 0 && (
        <div className="flex flex-col gap-0.5">
          {rows.map((r) => (
            <div key={r.carrier} className="flex items-center justify-between gap-3 text-xs">
              <span className="flex items-center gap-1.5">
                <CarrierSwatch color={colorFor(r.carrier)} />
                {nameFor(r.carrier)}
              </span>
              <span className="text-muted-foreground">{formatValue(r.value, unit)}</span>
            </div>
          ))}
        </div>
      )}
    </>
  )
}

function EdgeCard({
  index,
  geo,
  branchVals,
  branchUnit,
  flowVals,
  flowUnit,
}: {
  index: number
  geo: MapGeoResponse
  /** null when the width channel is off, hiding the width line entirely. A present-but-null per-edge value still shows a dash. */
  branchVals: (number | null)[] | null
  branchUnit: string
  /** null when the flow channel is off, hiding the flow line entirely. A present-but-null per-edge value still shows a dash. */
  flowVals: (number | null)[] | null
  flowUnit: string
}) {
  const name = geo.edges.name[index]
  const loc0 = geo.edges.loc0[index]
  const loc1 = geo.edges.loc1[index]
  const value = branchVals ? (branchVals[index] ?? null) : null
  const flowVal = flowVals ? (flowVals[index] ?? null) : null
  // The width value always reads loc0 -> loc1. When a flow is active, its
  // sign decides the direction instead, negative means power actually moves
  // loc1 -> loc0.
  const reversed = flowVal !== null && flowVal < 0
  const [from, to] = reversed ? [loc1, loc0] : [loc0, loc1]
  return (
    <>
      <div className="text-sm font-medium">{name}</div>
      <div className="text-xs text-muted-foreground">
        {from} → {to}
      </div>
      {branchVals !== null && (
        <div className="text-xs">
          {value === null ? "–" : formatValue(Math.abs(value), branchUnit)}
        </div>
      )}
      {flowVals !== null && (
        <div className="text-xs text-muted-foreground">
          {flowVal === null ? "–" : formatValue(Math.abs(flowVal), flowUnit)}
        </div>
      )}
    </>
  )
}

export function MapHoverCard({
  target,
  geo,
  busTable,
  branchVals,
  flowVals,
  busUnit,
  branchUnit,
  flowUnit,
  colorFor,
  nameFor,
  x,
  y,
  className,
}: {
  target: HoverTarget
  geo: MapGeoResponse
  busTable: BusTable | undefined
  /** The caller's already-resolved width values, aligned with `geo.edges` (MapView's memoized `branchVals`), so the card never recomputes the join per pointer move. Null when the width channel is off, hiding the width line entirely. */
  branchVals: (number | null)[] | null
  /** The caller's already-resolved flow values, aligned with `geo.edges`, or null when the flow channel is off. */
  flowVals: (number | null)[] | null
  busUnit: string
  branchUnit: string
  flowUnit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
  /** The pointer's offset in the card's positioned parent. */
  x: number
  y: number
  className?: string
}) {
  const { ref, offset } = useFlipToFit(x, y, target)
  return (
    <div
      ref={ref}
      className={cn(
        "absolute flex w-56 flex-col gap-1.5 rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        className,
      )}
      style={{ left: offset.left, top: offset.top }}
    >
      {target.kind === "bus" ? (
        <BusCard
          index={target.index}
          geo={geo}
          busTable={busTable}
          unit={busUnit}
          colorFor={colorFor}
          nameFor={nameFor}
        />
      ) : (
        <EdgeCard
          index={target.index}
          geo={geo}
          branchVals={branchVals}
          branchUnit={branchUnit}
          flowVals={flowVals}
          flowUnit={flowUnit}
        />
      )}
    </div>
  )
}
