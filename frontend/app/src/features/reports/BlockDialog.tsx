/**
 * Add or edit a block: pick what to show and how to show it.
 *
 * There is no renderer control. Which engine draws a shape is our problem, so the
 * form asks for a statistic and a chart shape and nothing about how it is drawn.
 */
import { useEffect, useState } from "react"
import { ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { cn } from "@/lib/utils"
import { humanize } from "@/lib/format"
import type { ChartBlock, KpiBlock, StatisticName, VizType } from "./blocks"
import { newChartBlock, statisticLabel, STATISTICS, VIZ_TYPES } from "./blocks"

type EditableBlock = ChartBlock | KpiBlock

const AGGS = [
  { value: "sum", label: "Sum" },
  { value: "mean", label: "Average" },
  { value: "max", label: "Maximum" },
  { value: "min", label: "Minimum" },
]

interface Form {
  statistic: StatisticName
  title: string
  viz: VizType
  /** A fraction of the column, 0 < width <= 1. */
  width: number
  agg: KpiBlock["agg"]
  unit: string
  /** Inverse of the API's `aggregate_time`, which reads backwards in a switch. */
  timeseries: boolean
  /** Comma-separated: one field beats a list editor for two entries. */
  groupby: string
  busCarrier: string
  niceNames: boolean
}

const params = (block: EditableBlock) => (block.parameters ?? {}) as Record<string, unknown>

function toForm(block: EditableBlock): Form {
  const p = params(block)
  return {
    statistic: block.statistic,
    title: block.title ?? "",
    viz: block.type === "chart" ? block.viz : "bar",
    width: block.width,
    agg: block.type === "kpi" ? block.agg : "sum",
    unit: block.type === "kpi" ? block.unit : "",
    timeseries: p.aggregate_time === false,
    groupby: Array.isArray(p.groupby) ? (p.groupby as string[]).join(", ") : "",
    busCarrier: typeof p.bus_carrier === "string" ? p.bus_carrier : "",
    niceNames: p.nice_names !== false,
  }
}

function fromForm(form: Form, base: EditableBlock): EditableBlock {
  const parameters: Record<string, unknown> = { nice_names: form.niceNames }
  const groups = form.groupby
    .split(",")
    .map((g) => g.trim())
    .filter(Boolean)
  if (groups.length) parameters.groupby = groups
  if (form.timeseries) parameters.aggregate_time = false
  if (form.busCarrier.trim()) parameters.bus_carrier = form.busCarrier.trim()

  if (base.type === "kpi") {
    return {
      ...base,
      statistic: form.statistic,
      title: form.title.trim() || statisticLabel(form.statistic),
      agg: form.agg,
      unit: form.unit.trim(),
      width: form.width,
      parameters,
    }
  }
  return {
    ...base,
    statistic: form.statistic,
    title: form.title.trim(),
    viz: form.viz,
    width: form.width,
    parameters,
  }
}

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The block being edited, taken from the fence its widget stands for. */
  block: EditableBlock | null
  onSubmit: (block: EditableBlock) => void
}

export function BlockDialog({ open, onOpenChange, block, onSubmit }: Props) {
  const base = block ?? newChartBlock()
  const [form, setForm] = useState<Form>(() => toForm(base))
  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }))
  // The width field keeps the text as typed, so "0." on the way to 0.33 survives the
  // keystroke. Only a value in range reaches the form, which is what Save submits.
  const [widthText, setWidthText] = useState(() => String(base.width))
  const [advancedOpen, setAdvancedOpen] = useState(false)

  // Opening is what loads the block; the fields are the user's while it stays open.
  useEffect(() => {
    if (open && block) {
      setForm(toForm(block))
      setWidthText(String(block.width))
      // A new block starts with Advanced collapsed, rather than inheriting
      // whatever the previous block in this same dialog instance left open.
      setAdvancedOpen(false)
    }
  }, [open, block])

  const isKpi = base.type === "kpi"
  const valid = !!form.statistic

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="md:max-w-md">
        <DialogHeader>
          <DialogTitle>{isKpi ? "Edit metric" : "Edit block"}</DialogTitle>
        </DialogHeader>

        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (!valid) return
            onSubmit(fromForm(form, base))
            onOpenChange(false)
          }}
          className="flex flex-col gap-4"
        >
          <Field>
            <FieldLabel htmlFor="block-statistic">Statistic</FieldLabel>
            <Select
              value={form.statistic}
              onValueChange={(v) => v && set("statistic", v as StatisticName)}
              // Without items the trigger shows the raw value instead of the label.
              items={STATISTICS.map((s) => ({ value: s, label: statisticLabel(s) }))}
            >
              <SelectTrigger id="block-statistic" autoFocus>
                <SelectValue />
              </SelectTrigger>
              <SelectContent className="max-h-72">
                {STATISTICS.map((s) => (
                  <SelectItem key={s} value={s}>
                    {statisticLabel(s)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field>
            <FieldLabel htmlFor="block-title">Title{isKpi ? "" : " (optional)"}</FieldLabel>
            <Input
              id="block-title"
              value={form.title}
              onChange={(e) => set("title", e.target.value)}
              placeholder={statisticLabel(form.statistic)}
            />
          </Field>

          {!isKpi && (
            <Field>
              <FieldLabel>Chart</FieldLabel>
              <ToggleGroup
                aria-label="Chart"
                variant="outline"
                value={[form.viz]}
                onValueChange={(v) => v[0] && set("viz", v[0] as VizType)}
                className="flex-wrap justify-start"
              >
                {VIZ_TYPES.map((viz) => (
                  <ToggleGroupItem key={viz} value={viz}>
                    {humanize(viz)}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </Field>
          )}

          <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen}>
            <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium text-muted-foreground hover:text-foreground">
              <ChevronRight
                className={cn("size-4 transition-transform", advancedOpen && "rotate-90")}
              />
              Advanced
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3 flex flex-col gap-4">
              {isKpi && (
                <div className="grid grid-cols-2 gap-4">
                  <Field>
                    <FieldLabel>Combine values by</FieldLabel>
                    <ToggleGroup
                      aria-label="Combine values by"
                      variant="outline"
                      value={[form.agg]}
                      onValueChange={(v) => v[0] && set("agg", v[0] as KpiBlock["agg"])}
                    >
                      {AGGS.map((a) => (
                        <ToggleGroupItem key={a.value} value={a.value}>
                          {a.label}
                        </ToggleGroupItem>
                      ))}
                    </ToggleGroup>
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="block-unit">Unit</FieldLabel>
                    <Input
                      id="block-unit"
                      value={form.unit}
                      onChange={(e) => set("unit", e.target.value)}
                      placeholder="MW"
                    />
                  </Field>
                </div>
              )}

              {/* A fraction of the reading column, so a row is composed rather than picked. */}
              <Field>
                <FieldLabel htmlFor="block-width">Width</FieldLabel>
                <Input
                  id="block-width"
                  type="number"
                  min={0.1}
                  max={1}
                  // Any fraction in range, matching the check below. A 0.05 step
                  // makes the browser reject values like 0.33 on submit.
                  step="any"
                  value={widthText}
                  onChange={(e) => {
                    setWidthText(e.target.value)
                    const w = Number(e.target.value)
                    if (w >= 0.1 && w <= 1) set("width", w)
                  }}
                  // Whatever was left half-typed or out of range reads back as the width in force.
                  onBlur={() => setWidthText(String(form.width))}
                />
              </Field>

              <div className="grid grid-cols-2 gap-4">
                <Field>
                  <FieldLabel htmlFor="block-groupby">Group by</FieldLabel>
                  <Input
                    id="block-groupby"
                    value={form.groupby}
                    onChange={(e) => set("groupby", e.target.value)}
                    placeholder="carrier"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="block-bus-carrier">Bus carrier (optional)</FieldLabel>
                  <Input
                    id="block-bus-carrier"
                    value={form.busCarrier}
                    onChange={(e) => set("busCarrier", e.target.value)}
                    placeholder="AC"
                  />
                </Field>
              </div>

              {!isKpi && (
                <div className="flex items-center justify-between">
                  <Label htmlFor="block-timeseries">Per snapshot</Label>
                  <Switch
                    id="block-timeseries"
                    checked={form.timeseries}
                    onCheckedChange={(v) => set("timeseries", v)}
                  />
                </div>
              )}
              <div className="flex items-center justify-between">
                <Label htmlFor="block-nice-names">Nice carrier names</Label>
                <Switch
                  id="block-nice-names"
                  checked={form.niceNames}
                  onCheckedChange={(v) => set("niceNames", v)}
                />
              </div>
            </CollapsibleContent>
          </Collapsible>

          <DialogFooter>
            <Button type="button" variant="outline" className="min-w-24" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" className="min-w-24" disabled={!valid}>
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
