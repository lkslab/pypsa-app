/**
 * The Parameters button and its non-modal popover. Two selects, Kind and
 * Network, sit above the generated param fields, so a plot pill (assistant-
 * placed or hand-inserted) is fully editable in place: `kind` choices come
 * from the whole registry (`kinds[].name`, labelled `title`), `network`
 * choices come from the project's own contents, labelled `name ?? id`. A
 * network id the project list doesn't carry (an assistant-placed chart on a
 * foreign network) still gets its own raw-id option rather than vanishing
 * from the select. `kind` is null while the node's own kind string doesn't
 * match anything in the registry, generated param fields have nothing to
 * draw against then, so only the two selects show.
 *
 * One field per discovery param, generated from `kind.params`, enum ->
 * select from `choices`, boolean -> switch, number -> input, string ->
 * input. Chart type is one generated field like any other (`role: "chart"`),
 * except its choices come from the kind's own `chart_types` rather than the
 * field's own `choices`, a param's Literal happens to list the same values
 * today, but `chart_types` is the contract `PlotKindInfo` actually makes for
 * what the kind can draw. Its own displayed default is `effectiveChart` (the
 * last render's actual `PlotRenderResponse.chart`) rather than the field's
 * static discovery default, since the backend derives the effective chart
 * from other params (e.g. `per`) and the two can disagree.
 *
 * A text/number field commits on blur or Enter, not per keystroke. An
 * intermediate typed prefix, like A of AC, would otherwise 422 the render
 * and flash the frame's error slot, and spend one undo step per character.
 * An enum/boolean field applies immediately, there is no intermediate state
 * to debounce past. A blank enum whose kind default is genuinely `null` (no
 * value lets the backend decide, e.g. `step`) gets a leading Automatic
 * choice that un-sets the param the same way clearing a text field does,
 * since a plain choice list would otherwise leave no way back to unset once
 * something else is picked.
 *
 * Same convention as the map lens' More popover (`features/map/editor.tsx`),
 * non-modal, and `onOpenChange` swallows every close reason except its own
 * header X and the trigger toggling it shut, so a param change never
 * dismisses it, the reader keeps tweaking while the chart re-renders live
 * underneath through `usePlotRender`. `defaultOpen` seeds the popover's own
 * open state once on mount, for a freshly-inserted chart (Task 4's Chart
 * slash item) that wants to open straight onto Kind/Network instead of a
 * second click.
 */
import { useEffect, useState } from "react"
import { SlidersHorizontal, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import type { PlotKindInfo, PlotParamFieldInfo } from "@/lib/api/client"

/** Not a value any real choice list carries, `Select` needs a non-empty
 * value for a genuinely unset field, since an empty string reads to the
 * primitive as no selection rather than as a real, pickable item. */
const AUTOMATIC_VALUE = "__automatic__"

function fieldChoices(kind: PlotKindInfo, field: PlotParamFieldInfo): string[] {
  return field.role === "chart" ? kind.chart_types : (field.choices ?? [])
}

/** The field's resolved value, an override folded over its own default. The
 * chart field's default is `effectiveChart` (what the backend actually
 * drew last render) rather than its static discovery default, so it reflects
 * a chart implied by another param (e.g. `per`) instead of stale. Directive
 * params are always strings (markdown attrs), so a boolean or number default
 * stringifies the same way a typed-in value would. This is what a boolean or
 * enum control's *value* is (they have no separate ghost state), and what a
 * text/number field only *ghosts*. */
function fieldValue(field: PlotParamFieldInfo, values: Record<string, string>, effectiveChart: string | null): string {
  const raw = values[field.name]
  if (raw !== undefined) return raw
  if (field.role === "chart" && effectiveChart) return effectiveChart
  return field.default === null || field.default === undefined ? "" : String(field.default)
}

/** A text/number field's own local draft, so a keystroke never itself writes
 * the attr, only losing focus or Enter does. Edits `rawValue` (the
 * directive's own override, blank when there isn't one) rather than the
 * default-filled resolved value `ParamField` computes, editing the resolved
 * value would make a default-backed param unclearable, since deleting a key
 * that was never in `values` to begin with leaves `rawValue` right back at
 * "", which resolves right back to the same default, snapping the input
 * back to a value that looks unedited. `placeholder` ghosts what a blank
 * override resolves to (the kind default, or, for the chart field, the last
 * render's actual chart), never fed into the draft itself. Resyncs from
 * `rawValue` on every external change, never off local edits by itself. */
function TextField({
  field,
  rawValue,
  placeholder,
  onCommit,
}: {
  field: PlotParamFieldInfo
  rawValue: string
  placeholder: string
  onCommit: (value: string) => void
}) {
  const [draft, setDraft] = useState(rawValue)
  useEffect(() => setDraft(rawValue), [rawValue])

  const commit = () => {
    if (draft !== rawValue) onCommit(draft)
  }

  return (
    <label className="flex items-center justify-between gap-2 py-0.5 text-xs text-muted-foreground">
      {field.name}
      <Input
        aria-label={field.name}
        type={field.type === "number" ? "number" : "text"}
        value={draft}
        placeholder={placeholder}
        className="h-6 w-28 text-xs"
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur()
        }}
      />
    </label>
  )
}

function ParamField({
  kind,
  field,
  values,
  effectiveChart,
  onChange,
}: {
  kind: PlotKindInfo
  field: PlotParamFieldInfo
  values: Record<string, string>
  effectiveChart: string | null
  onChange: (name: string, value: string) => void
}) {
  const value = fieldValue(field, values, effectiveChart)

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
    // A required field always has something to show, only an optional field
    // whose own default is genuinely absent needs a way back to unset.
    const automatic = !field.required && field.default === null
    const items = [
      ...(automatic ? [{ value: AUTOMATIC_VALUE, label: "Automatic" }] : []),
      ...choices.map((c) => ({ value: c, label: c })),
    ]
    const selected = automatic && value === "" ? AUTOMATIC_VALUE : value
    return (
      <div className="flex items-center justify-between gap-2 py-0.5 text-xs">
        <span className="text-muted-foreground">{field.name}</span>
        <Select
          value={selected}
          onValueChange={(v) => v && onChange(field.name, v === AUTOMATIC_VALUE ? "" : v)}
          items={items}
        >
          <SelectTrigger aria-label={field.name} className="h-6 w-28" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {automatic && <SelectItem value={AUTOMATIC_VALUE}>Automatic</SelectItem>}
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
    <TextField
      field={field}
      rawValue={values[field.name] ?? ""}
      placeholder={value}
      onCommit={(v) => onChange(field.name, v)}
    />
  )
}

export function ParamsPopover({
  kind,
  kinds,
  network,
  networks,
  values,
  effectiveChart,
  onChange,
  onKindChange,
  onNetworkChange,
  defaultOpen,
}: {
  /** Null while the node's own `kind` string doesn't match a registered one. */
  kind: PlotKindInfo | null
  kinds: PlotKindInfo[]
  network: string | null
  networks: { id: string; name?: string | null }[]
  values: Record<string, string>
  /** The last render's actual chart (`PlotRenderResponse.chart`), backing
   * the chart field's displayed default. Null before anything has rendered. */
  effectiveChart: string | null
  onChange: (name: string, value: string) => void
  onKindChange: (name: string) => void
  onNetworkChange: (id: string) => void
  /** Seeds the popover's own open state once on mount, never resynced from a
   * later prop change. */
  defaultOpen?: boolean
}) {
  const [open, setOpen] = useState(defaultOpen ?? false)

  // A network the project list doesn't carry (an assistant-placed chart on a
  // foreign network) still needs its own option, dropping it from the select
  // would silently swap the directive's network out from under the reader
  // the moment they opened this popover.
  const networkItems = [
    ...networks.map((n) => ({ value: n.id, label: n.name ?? n.id })),
    ...(network && !networks.some((n) => n.id === network) ? [{ value: network, label: network }] : []),
  ]
  const kindItems = kinds.map((k) => ({ value: k.name, label: k.title }))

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
          <div className="flex items-center justify-between gap-2 py-0.5 text-xs">
            <span className="text-muted-foreground">Kind</span>
            <Select value={kind?.name ?? ""} onValueChange={(v) => v && onKindChange(v)} items={kindItems}>
              <SelectTrigger aria-label="Kind" className="h-6 w-28" size="sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {kinds.map((k) => (
                  <SelectItem key={k.name} value={k.name}>
                    {k.title}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-center justify-between gap-2 py-0.5 text-xs">
            <span className="text-muted-foreground">Network</span>
            <Select value={network ?? ""} onValueChange={(v) => v && onNetworkChange(v)} items={networkItems}>
              <SelectTrigger aria-label="Network" className="h-6 w-28" size="sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {networkItems.map((n) => (
                  <SelectItem key={n.value} value={n.value}>
                    {n.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          {kind?.params.map((field) => (
            <ParamField
              key={field.name}
              kind={kind}
              field={field}
              values={values}
              effectiveChart={effectiveChart}
              onChange={onChange}
            />
          ))}
        </div>
      </PopoverContent>
    </Popover>
  )
}
