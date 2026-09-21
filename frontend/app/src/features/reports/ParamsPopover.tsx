/**
 * The Parameters button and its non-modal popover: one field per discovery
 * param, generated from `kind.params` — enum -> select from `choices`,
 * boolean -> switch, number -> input, string -> input. Chart type is one
 * generated field like any other (`role: "chart"`), except its choices come
 * from the kind's own `chart_types` rather than the field's own `choices` —
 * a param's Literal happens to list the same values today, but `chart_types`
 * is the contract `PlotKindInfo` actually makes for what the kind can draw.
 *
 * Same convention as the map lens' More popover (`features/map/editor.tsx`):
 * non-modal, and `onOpenChange` swallows every close reason except its own
 * header X and the trigger toggling it shut, so a param change never
 * dismisses it — the reader keeps tweaking while the chart re-renders live
 * underneath through `usePlotRender`.
 */
import { useState } from "react"
import { SlidersHorizontal, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import type { PlotKindInfo, PlotParamFieldInfo } from "@/lib/api/client"

function fieldChoices(kind: PlotKindInfo, field: PlotParamFieldInfo): string[] {
  return field.role === "chart" ? kind.chart_types : (field.choices ?? [])
}

/** The field's current value, the kind's own default filled in when the
 * directive carries no override yet — directive params are always strings
 * (markdown attrs), so a boolean or number default stringifies the same way
 * a typed-in value would. */
function fieldValue(field: PlotParamFieldInfo, values: Record<string, string>): string {
  const raw = values[field.name]
  if (raw !== undefined) return raw
  return field.default === null || field.default === undefined ? "" : String(field.default)
}

function ParamField({
  kind,
  field,
  values,
  onChange,
}: {
  kind: PlotKindInfo
  field: PlotParamFieldInfo
  values: Record<string, string>
  onChange: (name: string, value: string) => void
}) {
  const value = fieldValue(field, values)

  if (field.type === "boolean") {
    return (
      <label className="flex items-center justify-between gap-2 py-0.5 text-xs text-muted-foreground">
        {field.name}
        <Switch size="sm" checked={value === "true"} onCheckedChange={(v) => onChange(field.name, String(v))} />
      </label>
    )
  }

  if (field.type === "enum") {
    const choices = fieldChoices(kind, field)
    const items = choices.map((c) => ({ value: c, label: c }))
    return (
      <div className="flex items-center justify-between gap-2 py-0.5 text-xs">
        <span className="text-muted-foreground">{field.name}</span>
        <Select value={value} onValueChange={(v) => v && onChange(field.name, v)} items={items}>
          <SelectTrigger aria-label={field.name} className="h-6 w-28" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {choices.map((c) => (
              <SelectItem key={c} value={c}>
                {c}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    )
  }

  return (
    <label className="flex items-center justify-between gap-2 py-0.5 text-xs text-muted-foreground">
      {field.name}
      <Input
        aria-label={field.name}
        type={field.type === "number" ? "number" : "text"}
        value={value}
        className="h-6 w-28 text-xs"
        onChange={(e) => onChange(field.name, e.target.value)}
      />
    </label>
  )
}

export function ParamsPopover({
  kind,
  values,
  onChange,
}: {
  kind: PlotKindInfo
  values: Record<string, string>
  onChange: (name: string, value: string) => void
}) {
  const [open, setOpen] = useState(false)

  return (
    <Popover
      open={open}
      modal={false}
      onOpenChange={(next, eventDetails) => {
        if (next) {
          setOpen(true)
          return
        }
        if (eventDetails.reason === "trigger-press" || eventDetails.reason === "close-press") setOpen(false)
        // Any other reason (outside-press, escape-key, focus-out, ...) is swallowed,
        // the popover stays open so a param change never dismisses it.
      }}
    >
      <PopoverTrigger
        render={<IconButton label="Parameters" variant="ghost" size="icon-sm" className="rounded-full" />}
      >
        <SlidersHorizontal />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-64">
        <div className="mb-1 flex items-center justify-between gap-2">
          <span className="text-sm font-medium">Parameters</span>
          <IconButton label="Close" size="icon-sm" variant="ghost" onClick={() => setOpen(false)}>
            <X className="size-3.5" />
          </IconButton>
        </div>
        <div className="flex flex-col gap-1">
          {kind.params.map((field) => (
            <ParamField key={field.name} kind={kind} field={field} values={values} onChange={onChange} />
          ))}
        </div>
      </PopoverContent>
    </Popover>
  )
}
