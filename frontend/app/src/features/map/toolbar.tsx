/**
 * The map lens' toolbar: carrier, preset and metric pickers, the glyph scale
 * popover and the selection badge. Sits in the row MapView reserves above the
 * canvas. Results-only presets and metrics stay visible while a network has
 * no results, locked with a hint rather than hidden, so picking one is never
 * a dead end once the network solves.
 */
import { useEffect, useState } from "react"
import { Lock, Scaling, X } from "lucide-react"
import { Alert, AlertAction, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/icon-button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Slider } from "@/components/ui/slider"
import type { MapGeoResponse } from "@/lib/api/client"
import {
  BRANCH_METRICS,
  BUS_METRICS,
  PRESETS,
  presetOf,
  type BranchMetric,
  type BusMetric,
  type PresetId,
} from "./model"

/** log2(0.25) / log2(4), the slider's own domain - the scale itself is x0.25-x4. */
const SCALE_MIN = -2
const SCALE_MAX = 2
/** Sentinel for the preset select's disabled "Custom" entry, never a real preset id. */
const CUSTOM = "custom"

const toExponent = (scale: number) => Math.log2(scale)
const fromExponent = (exponent: number) => 2 ** exponent
/** One decimal loses the x0.25 floor to rounding (shows "x0.3"), so values
 * below 1 get a second decimal place instead. */
const formatScale = (scale: number) => (scale < 1 ? scale.toFixed(2) : scale.toFixed(1))

/** A preset needs a solve when either of its metrics does. */
function presetNeedsResults(id: PresetId): boolean {
  const preset = PRESETS[id]
  const bus = BUS_METRICS.find((m) => m.id === preset.buses)?.needsResults ?? false
  const branch = BRANCH_METRICS.find((m) => m.id === preset.branches)?.needsResults ?? false
  return bus || branch
}

function ToolbarField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <span>{label}</span>
      {children}
    </div>
  )
}

/** Trailing hint on a locked select item: a lock glyph plus why it is disabled. */
function LockedHint() {
  return (
    <span className="ml-auto flex items-center gap-1 pl-4 text-xs text-muted-foreground">
      <Lock className="size-3" />
      needs a solve
    </span>
  )
}

export function MapToolbar(props: {
  carriers: MapGeoResponse["carriers"]
  carrier: string
  onCarrier: (c: string) => void
  buses: BusMetric
  branches: BranchMetric
  onMetrics: (patch: { preset?: string; buses?: BusMetric; branches?: BranchMetric }) => void
  resolved: { bus: { metric: BusMetric; fallback: boolean }; branch: { metric: BranchMetric; fallback: boolean } }
  hasResults: boolean
  scale: number
  onScale: (s: number) => void
  selectionCount: number
  onClearSelection: () => void
}) {
  const {
    carriers,
    carrier,
    onCarrier,
    buses,
    branches,
    onMetrics,
    resolved,
    hasResults,
    scale,
    onScale,
    selectionCount,
    onClearSelection,
  } = props

  // The slider drags in exponent space so it reads as logarithmic. Only the
  // commit writes back to the tab, so a drag never spams history.
  const [exponent, setExponent] = useState(() => toExponent(scale))
  useEffect(() => setExponent(toExponent(scale)), [scale])

  const [bannerDismissed, setBannerDismissed] = useState(false)

  const preset = presetOf(buses, branches)
  const presetIds = Object.keys(PRESETS) as PresetId[]

  const carrierItems = carriers.map((c) => ({
    value: c.name,
    label: `${c.name} (${c.buses} buses, ${c.branches} branches)`,
  }))

  const presetItems = [
    ...(preset === null ? [{ value: CUSTOM, label: "Custom" }] : []),
    ...presetIds.map((id) => ({ value: id, label: PRESETS[id].label })),
  ]

  const busLabel = (m: (typeof BUS_METRICS)[number]) =>
    m.id === buses && resolved.bus.fallback ? `${m.label} (showing installed capacity)` : m.label
  const branchLabel = (m: (typeof BRANCH_METRICS)[number]) =>
    m.id === branches && resolved.branch.fallback ? `${m.label} (showing nominal capacity)` : m.label

  const busItems = BUS_METRICS.map((m) => ({ value: m.id, label: busLabel(m) }))
  const branchItems = BRANCH_METRICS.map((m) => ({ value: m.id, label: branchLabel(m) }))

  const pickPreset = (id: string) => {
    if (id === CUSTOM) return
    const p = PRESETS[id as PresetId]
    onMetrics({ preset: id, buses: p.buses, branches: p.branches })
  }

  return (
    <div className="flex shrink-0 flex-wrap items-center gap-2 border-b bg-background px-3 py-2">
      <ToolbarField label="Carrier">
        <Select value={carrier} onValueChange={(v) => v && onCarrier(v)} items={carrierItems}>
          <SelectTrigger className="w-56" size="sm">
            <SelectValue placeholder="Select carrier" />
          </SelectTrigger>
          <SelectContent>
            {carriers.map((c) => (
              <SelectItem key={c.name} value={c.name}>
                {c.name} ({c.buses} buses, {c.branches} branches)
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </ToolbarField>

      <ToolbarField label="Preset">
        <Select value={preset ?? CUSTOM} onValueChange={(v) => v && pickPreset(v)} items={presetItems}>
          <SelectTrigger className="w-32" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {preset === null && (
              <SelectItem value={CUSTOM} disabled>
                Custom
              </SelectItem>
            )}
            {presetIds.map((id) => {
              const locked = !hasResults && presetNeedsResults(id)
              return (
                <SelectItem key={id} value={id} disabled={locked}>
                  {PRESETS[id].label}
                  {locked && <LockedHint />}
                </SelectItem>
              )
            })}
          </SelectContent>
        </Select>
      </ToolbarField>

      <ToolbarField label="Bus metric">
        <Select value={buses} onValueChange={(v) => v && onMetrics({ buses: v as BusMetric, preset: "" })} items={busItems}>
          <SelectTrigger className="w-52" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {BUS_METRICS.map((m) => {
              const locked = !hasResults && m.needsResults
              return (
                <SelectItem key={m.id} value={m.id} disabled={locked}>
                  {busLabel(m)}
                  {locked && <LockedHint />}
                </SelectItem>
              )
            })}
          </SelectContent>
        </Select>
      </ToolbarField>

      <ToolbarField label="Branch metric">
        <Select
          value={branches}
          onValueChange={(v) => v && onMetrics({ branches: v as BranchMetric, preset: "" })}
          items={branchItems}
        >
          <SelectTrigger className="w-52" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {BRANCH_METRICS.map((m) => {
              const locked = !hasResults && m.needsResults
              return (
                <SelectItem key={m.id} value={m.id} disabled={locked}>
                  {branchLabel(m)}
                  {locked && <LockedHint />}
                </SelectItem>
              )
            })}
          </SelectContent>
        </Select>
      </ToolbarField>

      <div className="ml-auto flex items-center gap-2">
        {!hasResults && !bannerDismissed && (
          <Alert className="w-80 bg-popover shadow-sm ring-1 ring-foreground/10">
            <AlertAction>
              <IconButton label="Dismiss" size="icon-sm" variant="ghost" onClick={() => setBannerDismissed(true)}>
                <X className="size-3.5" />
              </IconButton>
            </AlertAction>
            <AlertDescription>
              No results yet - showing installed capacity. Solve the network to unlock optimal capacity, expansion
              and cost.
            </AlertDescription>
          </Alert>
        )}

        {selectionCount > 0 && (
          <Badge variant="secondary" className="h-7 gap-1.5 rounded-full px-2.5 text-xs">
            {selectionCount} selected
            <button
              type="button"
              aria-label="Clear selection"
              onClick={onClearSelection}
              className="rounded-full p-0.5 hover:bg-foreground/10"
            >
              <X className="size-3" />
            </button>
          </Badge>
        )}

        <Popover>
          <PopoverTrigger render={<IconButton label="Glyph scale" variant="ghost" size="icon-sm" />}>
            <Scaling />
          </PopoverTrigger>
          <PopoverContent align="end" className="w-56">
            <div className="flex items-center justify-between text-sm">
              <span>Glyph scale</span>
              <span className="text-muted-foreground">x{formatScale(fromExponent(exponent))}</span>
            </div>
            <Slider
              min={SCALE_MIN}
              max={SCALE_MAX}
              step={0.05}
              value={exponent}
              onValueChange={(v) => setExponent(v as number)}
              onValueCommitted={(v) => onScale(fromExponent(v as number))}
            />
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setExponent(0)
                onScale(1)
              }}
            >
              Reset
            </Button>
          </PopoverContent>
        </Popover>
      </div>
    </div>
  )
}
