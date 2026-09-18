/**
 * The map lens' hover card, rendered by MapView near the pointer over deck.gl's
 * overlay `onHover`. A bus shows its signed per-carrier breakdown, an edge its
 * endpoints and metric value. Plain data props, no state, no harness needed.
 */
import type { CSSProperties, Ref } from "react"
import { CarrierSwatch } from "@/components/ComponentValue"
import type { MapGeoResponse } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import { breakdown, formatValue, type BusTable } from "./model"

const BREAKDOWN_CAP = 6

export type HoverTarget = { kind: "bus"; index: number } | { kind: "edge"; index: number }

/** Positioning props the parent threads through, since the card floats at the pick's screen coordinates. */
interface PositionProps {
  className?: string
  style?: CSSProperties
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
  value,
  flows,
  unit,
}: {
  index: number
  geo: MapGeoResponse
  value: number | null
  flows: boolean
  unit: string
}) {
  const name = geo.edges.name[index]
  const loc0 = geo.edges.loc0[index]
  const loc1 = geo.edges.loc1[index]
  // A capacity value (flows false) always reads loc0 -> loc1. A flow's sign
  // decides the direction: negative means power actually moves loc1 -> loc0.
  const reversed = flows && value !== null && value < 0
  const [from, to] = reversed ? [loc1, loc0] : [loc0, loc1]
  return (
    <>
      <div className="text-sm font-medium">{name}</div>
      <div className="text-xs text-muted-foreground">
        {from} → {to}
      </div>
      <div className="text-xs">{value === null ? "–" : formatValue(Math.abs(value), unit)}</div>
    </>
  )
}

export function MapHoverCard({
  ref,
  target,
  geo,
  busTable,
  branchVals,
  flows,
  unit,
  colorFor,
  nameFor,
  className,
  style,
}: {
  ref?: Ref<HTMLDivElement>
  target: HoverTarget
  geo: MapGeoResponse
  busTable: BusTable | undefined
  /** The caller's already-resolved branch values, aligned with `geo.edges` (MapView's memoized `branchVals`), so the card never recomputes the join per pointer move. */
  branchVals: (number | null)[]
  /** `branchVals` are signed flows: the edge card's direction flips with the sign and shows the absolute value. */
  flows: boolean
  unit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
} & PositionProps) {
  return (
    <div
      ref={ref}
      className={cn(
        "absolute flex w-56 flex-col gap-1.5 rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        className,
      )}
      style={style}
    >
      {target.kind === "bus" ? (
        <BusCard index={target.index} geo={geo} busTable={busTable} unit={unit} colorFor={colorFor} nameFor={nameFor} />
      ) : (
        <EdgeCard index={target.index} geo={geo} value={branchVals[target.index] ?? null} flows={flows} unit={unit} />
      )}
    </div>
  )
}
