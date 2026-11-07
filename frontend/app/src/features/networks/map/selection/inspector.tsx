/**
 * The map's inspector panel: a right-side detail view for the current
 * selection, one bus, one branch or a multi-location set. Plain data props
 * plus onSelect (drill into a set), onClose (clear the selection) and
 * onShowInTables (jump to the tables section), no internal state.
 */
import { X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { CarrierSwatch } from "@/components/ComponentValue"
import type { MapGeoResponse } from "@/lib/api/types"
import { formatNumber } from "@/lib/format"
import type { BusTable } from "../data/tables"
import { formatValue } from "../glyphs/format"
import { aggregate, breakdown } from "../glyphs/glyphs"
import type { InspectorTarget } from "./selection"

const BRANCH_CAP = 6

/** First `n` items, plus how many were left off. */
function capped<T>(items: T[], n: number): { shown: T[]; overflow: number } {
  return { shown: items.slice(0, n), overflow: Math.max(0, items.length - n) }
}

function PanelHeader({ title, onClose }: { title: string; onClose: () => void }) {
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <div className="truncate text-sm font-medium">{title}</div>
      <IconButton label="Close" size="icon-sm" variant="ghost" onClick={onClose}>
        <X className="size-3.5" />
      </IconButton>
    </div>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-muted-foreground">{label}</span>
      <span className="truncate">{children}</span>
    </div>
  )
}

function CarrierRow({
  carrier,
  value,
  unit,
  colorFor,
  nameFor,
}: {
  carrier: string
  value: number
  unit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
}) {
  return (
    <div className="flex items-center justify-between gap-2 text-xs">
      <span className="flex min-w-0 items-center gap-1.5 truncate">
        <CarrierSwatch color={colorFor(carrier)} />
        <span className="truncate">{nameFor(carrier)}</span>
      </span>
      <span className="shrink-0 text-muted-foreground">{formatValue(value, unit)}</span>
    </div>
  )
}

function BusPanel({
  index,
  geo,
  busTable,
  split,
  busUnit,
  colorFor,
  nameFor,
  onClose,
  onShowInTables,
}: {
  index: number
  geo: MapGeoResponse
  busTable: BusTable | undefined
  split: boolean
  busUnit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
  onClose: () => void
  onShowInTables: (component: string, row: string) => void
}) {
  const location = geo.locations.name[index]
  const bus = geo.locations.bus[index]
  const country = geo.locations.country[index]
  const vNom = geo.locations.v_nom[index]
  const rows = busTable ? breakdown(busTable, bus) : []
  const total = rows.reduce((sum, r) => sum + r.value, 0)
  const supply = rows.filter((r) => r.value > 0)
  const withdrawal = rows.filter((r) => r.value < 0).map((r) => ({ ...r, value: -r.value }))
  const supplyTotal = supply.reduce((sum, r) => sum + r.value, 0)
  const withdrawalTotal = withdrawal.reduce((sum, r) => sum + r.value, 0)
  const touching = geo.edges.name.filter(
    (_, i) => geo.edges.loc0[i] === location || geo.edges.loc1[i] === location,
  )
  const { shown: branchesShown, overflow } = capped(touching, BRANCH_CAP)

  return (
    <>
      <PanelHeader title={location} onClose={onClose} />
      <div className="mb-2 text-xs text-muted-foreground">
        {`${bus} · ${geo.carrier ?? "–"} · ${vNom != null ? `${vNom} kV` : "–"} · ${country ?? "–"}`}
      </div>
      {/* busTable is undefined until a size source resolves - render nothing rather than a bare "0" total. */}
      {busTable && <div className="mb-3 text-sm font-medium">{formatValue(total, busUnit)}</div>}

      {!split && rows.length > 0 && (
        <div className="mb-3 flex flex-col gap-1">
          <div className="text-xs font-medium text-muted-foreground">By carrier</div>
          {rows.map((r) => (
            <CarrierRow
              key={r.carrier}
              carrier={r.carrier}
              value={r.value}
              unit={busUnit}
              colorFor={colorFor}
              nameFor={nameFor}
            />
          ))}
        </div>
      )}

      {split && supply.length > 0 && (
        <div className="mb-3 flex flex-col gap-1">
          <div className="flex items-center justify-between gap-2 text-xs font-medium text-muted-foreground">
            <span>Supply</span>
            <span>{formatValue(supplyTotal, busUnit)}</span>
          </div>
          {supply.map((r) => (
            <CarrierRow
              key={r.carrier}
              carrier={r.carrier}
              value={r.value}
              unit={busUnit}
              colorFor={colorFor}
              nameFor={nameFor}
            />
          ))}
        </div>
      )}

      {split && withdrawal.length > 0 && (
        <div className="mb-3 flex flex-col gap-1">
          <div className="flex items-center justify-between gap-2 text-xs font-medium text-muted-foreground">
            <span>Withdrawal</span>
            <span>{formatValue(withdrawalTotal, busUnit)}</span>
          </div>
          {withdrawal.map((r) => (
            <CarrierRow
              key={r.carrier}
              carrier={r.carrier}
              value={r.value}
              unit={busUnit}
              colorFor={colorFor}
              nameFor={nameFor}
            />
          ))}
        </div>
      )}

      {touching.length > 0 && (
        <div className="mb-3 flex flex-col gap-1">
          <div className="text-xs font-medium text-muted-foreground">Branches</div>
          <div className="flex flex-col gap-0.5 text-xs">
            {branchesShown.map((name) => (
              <div key={name} className="truncate">
                {name}
              </div>
            ))}
            {overflow > 0 && <div className="text-muted-foreground">+{overflow} more</div>}
          </div>
        </div>
      )}

      <Button variant="outline" size="sm" onClick={() => onShowInTables("Bus", bus)}>
        Show in tables
      </Button>
    </>
  )
}

function BranchPanel({
  index,
  geo,
  branchVals,
  branchLabel,
  branchUnit,
  branchColorVals,
  branchColorLabel,
  branchColorUnit,
  flowVals,
  flowUnit,
  colorFor,
  nameFor,
  onClose,
  onShowInTables,
}: {
  index: number
  geo: MapGeoResponse
  /** Per-edge width-channel values aligned with `geo.edges`, or null when the width channel is off. */
  branchVals: (number | null)[] | null
  branchLabel: string | null
  branchUnit: string
  /** Per-edge colour-channel values aligned with `geo.edges`, or null when the colour channel is off. */
  branchColorVals: (number | null)[] | null
  branchColorLabel: string | null
  branchColorUnit: string
  /** The caller's resolved per-edge flow values, aligned with `geo.edges`, or null when the flow channel is off. */
  flowVals: (number | null)[] | null
  flowUnit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
  onClose: () => void
  onShowInTables: (component: string, row: string) => void
}) {
  const { component, name, carrier, loc0, loc1, length } = geo.edges
  const edgeName = name[index]
  const edgeComponent = component[index]
  const edgeCarrier = carrier[index]
  const width = branchVals ? (branchVals[index] ?? null) : null
  const color = branchColorVals ? (branchColorVals[index] ?? null) : null
  const flow = flowVals ? (flowVals[index] ?? null) : null
  // A negative flow means power actually moves loc1 -> loc0.
  const flowReversed = flow !== null && flow < 0
  const [flowFrom, flowTo] = flowReversed ? [loc1[index], loc0[index]] : [loc0[index], loc1[index]]

  return (
    <>
      <PanelHeader title={edgeName} onClose={onClose} />
      <div className="mb-3 flex flex-col gap-1 text-xs">
        <Row label="Component">{edgeComponent}</Row>
        <Row label="Carrier">
          {edgeCarrier ? (
            <span className="flex items-center justify-end gap-1.5">
              <CarrierSwatch color={colorFor(edgeCarrier)} />
              {nameFor(edgeCarrier)}
            </span>
          ) : (
            "–"
          )}
        </Row>
        <Row label="Route">{`${loc0[index]} → ${loc1[index]}`}</Row>
        {/* Length carries no unit in the payload, assumed km per PyPSA/pypsa-eur convention. */}
        <Row label="Length">
          {length[index] != null ? `${formatNumber(length[index])} km` : "–"}
        </Row>
        {branchVals !== null && (
          <Row label={branchLabel ?? ""}>
            {width !== null ? formatValue(width, branchUnit) : "–"}
          </Row>
        )}
        {branchColorVals !== null && (
          <Row label={branchColorLabel ?? ""}>
            {color !== null ? formatValue(color, branchColorUnit) : "–"}
          </Row>
        )}
        {flowVals !== null && (
          <Row label="Flow">
            {flow === null ? (
              "–"
            ) : (
              <span className="flex items-center justify-end gap-1.5">
                {`${flowFrom} → ${flowTo}`}
                <span className="text-muted-foreground">
                  {formatValue(Math.abs(flow), flowUnit)}
                </span>
              </span>
            )}
          </Row>
        )}
      </div>

      <Button variant="outline" size="sm" onClick={() => onShowInTables(edgeComponent, edgeName)}>
        Show in tables
      </Button>
    </>
  )
}

function SetPanel({
  locations,
  geo,
  busTable,
  busUnit,
  colorFor,
  nameFor,
  onSelect,
  onClose,
}: {
  locations: string[]
  geo: MapGeoResponse
  busTable: BusTable | undefined
  busUnit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
  onSelect: (location: string) => void
  onClose: () => void
}) {
  const busByLocation = new Map(
    geo.locations.name.map((locationName, i) => [locationName, geo.locations.bus[i]]),
  )
  const buses = locations.flatMap((loc) => {
    const bus = busByLocation.get(loc)
    return bus ? [bus] : []
  })
  const rows = busTable ? aggregate(busTable, buses).rows : []

  return (
    <>
      <PanelHeader title={`${locations.length} buses selected`} onClose={onClose} />

      {rows.length > 0 && (
        <div className="mb-3 flex flex-col gap-1">
          {rows.map((r) => (
            <CarrierRow
              key={r.carrier}
              carrier={r.carrier}
              value={r.value}
              unit={busUnit}
              colorFor={colorFor}
              nameFor={nameFor}
            />
          ))}
        </div>
      )}

      <div className="flex flex-col gap-0.5">
        {locations.map((loc) => (
          <button
            key={loc}
            type="button"
            onClick={() => onSelect(loc)}
            className="truncate rounded-md px-1 py-0.5 text-left text-xs hover:bg-muted"
          >
            {loc}
          </button>
        ))}
      </div>
    </>
  )
}

export function MapInspector(props: {
  target: InspectorTarget
  geo: MapGeoResponse
  busTable: BusTable | undefined
  branchVals: (number | null)[] | null
  branchLabel: string | null
  branchUnit: string
  branchColorVals: (number | null)[] | null
  branchColorLabel: string | null
  branchColorUnit: string
  /** The caller's resolved per-edge flow values, aligned with `geo.edges`, or null when the flow channel is off. */
  flowVals: (number | null)[] | null
  split: boolean
  busUnit: string
  flowUnit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
  onSelect: (location: string) => void
  onClose: () => void
  onShowInTables: (component: string, row: string) => void
}) {
  const {
    target,
    geo,
    busTable,
    branchVals,
    branchLabel,
    branchUnit,
    branchColorVals,
    branchColorLabel,
    branchColorUnit,
    flowVals,
    split,
    busUnit,
    flowUnit,
    colorFor,
    nameFor,
    onSelect,
    onClose,
    onShowInTables,
  } = props

  return (
    <div className="pointer-events-auto animate-in fade-in slide-in-from-right-4 flex min-h-0 w-72 flex-col overflow-y-auto rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10 duration-200">
      {target.kind === "bus" && (
        <BusPanel
          index={target.index}
          geo={geo}
          busTable={busTable}
          split={split}
          busUnit={busUnit}
          colorFor={colorFor}
          nameFor={nameFor}
          onClose={onClose}
          onShowInTables={onShowInTables}
        />
      )}
      {target.kind === "branch" && (
        <BranchPanel
          index={target.index}
          geo={geo}
          branchVals={branchVals}
          branchLabel={branchLabel}
          branchUnit={branchUnit}
          branchColorVals={branchColorVals}
          branchColorLabel={branchColorLabel}
          branchColorUnit={branchColorUnit}
          flowVals={flowVals}
          flowUnit={flowUnit}
          colorFor={colorFor}
          nameFor={nameFor}
          onClose={onClose}
          onShowInTables={onShowInTables}
        />
      )}
      {target.kind === "set" && (
        <SetPanel
          locations={target.locations}
          geo={geo}
          busTable={busTable}
          busUnit={busUnit}
          colorFor={colorFor}
          nameFor={nameFor}
          onSelect={onSelect}
          onClose={onClose}
        />
      )}
    </div>
  )
}
