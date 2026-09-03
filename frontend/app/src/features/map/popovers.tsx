/**
 * The map lens' two click popovers, a location's buses, units, conversions
 * and touching branches, and a single branch's own fields. Both read straight
 * off the `MapGeoResponse` column arrays by index, the same row shape the
 * deck.gl pick handlers hand back, so the parent never rebuilds a lookup.
 */
import type { CSSProperties, ReactNode } from "react"
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { formatNumber } from "@/lib/format"
import { cn } from "@/lib/utils"
import type { MapGeoResponse, MapUnitGroup } from "@/lib/api/client"

/** Positioning props the parent thread through, since both popovers are
 * absolutely placed inside the map container at a pick's screen coordinates. */
interface PositionProps {
  className?: string
  style?: CSSProperties
}

export const GROUP_CAP = 6

/** `items` truncated to `cap` (default `GROUP_CAP`), with the overflow count. */
export function capped<T>(items: T[], cap: number = GROUP_CAP): { shown: T[]; more: number } {
  if (items.length <= cap) return { shown: items, more: 0 }
  return { shown: items.slice(0, cap), more: items.length - cap }
}

function CloseButton({ onClose }: { onClose: () => void }) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-xs"
      aria-label="Close"
      onClick={onClose}
      className="absolute top-1.5 right-1.5"
    >
      <X className="size-3.5" />
    </Button>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <div className="text-xs font-medium text-muted-foreground">{title}</div>
      {children}
    </div>
  )
}

function More({ count }: { count: number }) {
  if (count <= 0) return null
  return <div className="text-xs text-muted-foreground">+{count} more</div>
}

/** `component · carrier · count` rows for a unit group section (Generators, Storage, Loads). */
function UnitGroupSection({ title, groups }: { title: string; groups: MapUnitGroup[] }) {
  if (groups.length === 0) return null
  const { shown, more } = capped(groups)
  return (
    <Section title={title}>
      {shown.map((g, i) => (
        <div key={i} className="flex items-center justify-between text-sm">
          <span>{g.carrier || "–"}</span>
          <span className="text-muted-foreground">
            {g.count} · {formatNumber(g.capacity)}
          </span>
        </div>
      ))}
      <More count={more} />
    </Section>
  )
}

export function LocationPopover({
  geo,
  index,
  onClose,
  className,
  style,
}: {
  geo: MapGeoResponse
  index: number
  onClose: () => void
} & PositionProps) {
  const name = geo.locations.name[index]
  const bus = geo.locations.bus[index]
  const vNom = geo.locations.v_nom[index]
  const country = geo.locations.country[index]

  const groups = geo.units[name] ?? []
  const generators = groups.filter((g) => g.component === "Generator")
  const storage = groups.filter((g) => g.component === "StorageUnit" || g.component === "Store")
  const loads = groups.filter((g) => g.component === "Load")

  const conversions = geo.conversions[name] ?? []
  const { shown: shownConversions, more: moreConversions } = capped(conversions)

  const branches: { name: string; component: string; other: string }[] = []
  for (let i = 0; i < geo.edges.name.length; i++) {
    const loc0 = geo.edges.loc0[i]
    const loc1 = geo.edges.loc1[i]
    if (loc0 !== name && loc1 !== name) continue
    branches.push({
      name: geo.edges.name[i],
      component: geo.edges.component[i],
      other: loc0 === name ? loc1 : loc0,
    })
  }
  const { shown: shownBranches, more: moreBranches } = capped(branches)

  return (
    <div
      className={cn(
        "absolute flex w-64 flex-col gap-3 rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        className,
      )}
      style={style}
    >
      <CloseButton onClose={onClose} />
      <div className="flex flex-col gap-0.5 pr-5">
        <div className="text-sm font-medium">{name}</div>
        <div className="text-xs text-muted-foreground">
          {bus} · {geo.carrier}
          {vNom !== null && ` · ${formatNumber(vNom)} kV`}
          {country && ` · ${country}`}
        </div>
      </div>

      <UnitGroupSection title="Generators" groups={generators} />
      <UnitGroupSection title="Storage" groups={storage} />
      <UnitGroupSection title="Loads" groups={loads} />

      {conversions.length > 0 && (
        <Section title="Conversions">
          {shownConversions.map((c) => (
            <div key={c.name} className="flex items-center justify-between text-sm">
              <span>
                {c.name}: {c.from_carrier} → {c.to_carrier}
              </span>
              <span className="text-muted-foreground">{formatNumber(c.capacity)}</span>
            </div>
          ))}
          <More count={moreConversions} />
        </Section>
      )}

      {branches.length > 0 && (
        <Section title="Branches">
          {shownBranches.map((b) => (
            <div key={b.name} className="flex items-center justify-between text-sm">
              <span>
                {b.name} · {b.component}
              </span>
              <span className="text-muted-foreground">{b.other}</span>
            </div>
          ))}
          <More count={moreBranches} />
        </Section>
      )}
    </div>
  )
}

export function EdgePopover({
  geo,
  index,
  onClose,
  className,
  style,
}: {
  geo: MapGeoResponse
  index: number
  onClose: () => void
} & PositionProps) {
  const name = geo.edges.name[index]
  const component = geo.edges.component[index]
  const carrier = geo.edges.carrier[index]
  const loc0 = geo.edges.loc0[index]
  const loc1 = geo.edges.loc1[index]
  const capacity = geo.edges.capacity[index]
  const length = geo.edges.length[index]

  return (
    <div
      className={cn(
        "absolute flex w-56 flex-col gap-1.5 rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        className,
      )}
      style={style}
    >
      <CloseButton onClose={onClose} />
      <div className="pr-5 text-sm font-medium">{name}</div>
      <div className="flex flex-col gap-1 text-sm">
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Component</span>
          <span>{component}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Carrier</span>
          <span>{carrier || "–"}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Route</span>
          <span>
            {loc0} → {loc1}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Capacity</span>
          <span>{formatNumber(capacity)}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-muted-foreground">Length</span>
          <span>{formatNumber(length)}</span>
        </div>
      </div>
    </div>
  )
}
