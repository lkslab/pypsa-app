/**
 * The Size/Width chips, the Flow toggle and the More popover: the encoding editor that
 * sits in the map toolbar. A chip's own popover is ordinary and dismissable -
 * picking a source applies immediately and closes it. The More popover is
 * non-modal and never closes on map interaction: only its header X and the
 * trigger itself (toggling it shut) close it, so it can stay open while the
 * user pans, clicks or hovers the map to see live changes.
 */
import { type ReactNode, useEffect, useState } from "react"
import { SlidersHorizontal, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { COLORMAPS, type Colormap } from "@/components/map"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import { Toggle } from "@/components/ui/toggle"
import type { MapSourcesResponse } from "@/lib/api/types"
import {
  channelLabel,
  pickerGroups,
  pieApplicable,
  splitApplicable,
  type Channel,
  type ChannelResolution,
  type PickerChannel,
  type SourceRef,
} from "./model"
import { SourcePicker } from "./picker"

export interface EncodingProps {
  sources: MapSourcesResponse | undefined
  resolutions: Record<Channel, ChannelResolution>
  onChannel: (channel: PickerChannel, ref: SourceRef | null) => void
  /** False hides the Flow controls, the network has no flows. */
  flowAvailable: boolean
  flowOn: boolean
  onFlow: (v: boolean) => void
  pie: boolean
  onPie: (v: boolean) => void
  split: boolean
  onSplit: (v: boolean) => void
  scale: number
  onScale: (s: number) => void
  busColormap: Colormap
  onBusColormap: (c: Colormap) => void
  branchColormap: Colormap
  onBranchColormap: (c: Colormap) => void
}

const CHANNEL_LABEL: Record<PickerChannel, string> = {
  size: "Size",
  buscolor: "Bus color",
  width: "Width",
  branchcolor: "Branch color",
}

/** Capitalizes a colormap name for display, e.g. `viridis` -> `Viridis`. */
const cap = (c: Colormap) => c[0].toUpperCase() + c.slice(1)

/** log2(0.25) / log2(4), the slider's own domain - the scale itself is x0.25-x4. */
const SCALE_MIN = -2
const SCALE_MAX = 2

const toExponent = (scale: number) => Math.log2(scale)
const fromExponent = (exponent: number) => 2 ** exponent
/** One decimal loses the x0.25 floor to rounding (shows "x0.3"), so values
 * below 1 get a second decimal place instead. */
const formatScale = (scale: number) => (scale < 1 ? scale.toFixed(2) : scale.toFixed(1))

/**
 * A channel's picker trigger: a pill showing the channel name, plus the
 * resolved source's label once one is chosen. Its own popover is ordinary - picking a source applies
 * immediately and closes it.
 */
function ChannelPickerTrigger({
  channel,
  sources,
  resolutions,
  onChannel,
}: { channel: PickerChannel } & Pick<EncodingProps, "sources" | "resolutions" | "onChannel">) {
  const [open, setOpen] = useState(false)
  const res = resolutions[channel]
  const label = channelLabel(res)
  const value = res.state === "active" ? res.ref : null

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={<Button variant="outline" size="xs" shape="pill" className="h-7 gap-1.5 px-2.5" />}
      >
        {label === null ? CHANNEL_LABEL[channel] : `${CHANNEL_LABEL[channel]} – ${label}`}
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64 p-1">
        <SourcePicker
          groups={pickerGroups(sources, channel)}
          value={value}
          onChange={(ref) => {
            onChannel(channel, ref)
            setOpen(false)
          }}
        />
      </PopoverContent>
    </Popover>
  )
}

/** The Size and Width chips plus the Flow toggle, directly editable in the toolbar. */
export function EncodingChips(
  props: Pick<
    EncodingProps,
    "sources" | "resolutions" | "onChannel" | "flowAvailable" | "flowOn" | "onFlow"
  >,
) {
  const { flowAvailable, flowOn, onFlow, ...pickers } = props
  return (
    <div className="contents">
      <ChannelPickerTrigger channel="size" {...pickers} />
      <ChannelPickerTrigger channel="width" {...pickers} />
      {flowAvailable && (
        <Toggle variant="outline" size="sm" shape="pill" pressed={flowOn} onPressedChange={onFlow}>
          Flow
        </Toggle>
      )}
    </div>
  )
}

/** The compact colormap picker under an active color channel row. */
function ColormapSelect({
  label,
  value,
  onChange,
}: {
  label: string
  value: Colormap
  onChange: (c: Colormap) => void
}) {
  const items = COLORMAPS.map((c) => ({ value: c, label: cap(c) }))
  return (
    <Select value={value} onValueChange={(v) => v && onChange(v as Colormap)} items={items}>
      <SelectTrigger aria-label={`${label} colormap`} className="ml-auto h-6 w-28" size="sm">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {COLORMAPS.map((c) => (
          <SelectItem key={c} value={c}>
            {cap(c)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/** A labeled switch row. Wraps the switch in the label so its accessible name comes from the text, matching LogViewer's Wrap/Autoscroll switches. */
function SwitchRow({
  label,
  checked,
  onCheckedChange,
  disabled,
}: {
  label: string
  checked: boolean
  onCheckedChange: (v: boolean) => void
  disabled?: boolean
}) {
  return (
    <label className="flex items-center justify-between gap-2 py-0.5 pl-2 text-xs text-muted-foreground">
      {label}
      <Switch size="sm" checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} />
    </label>
  )
}

/** One labelled group of the encoding popover, ruled off from the one above. */
function EditorSection({
  title,
  first,
  children,
}: {
  title: string
  first?: boolean
  children: ReactNode
}) {
  return (
    <section className={first ? "flex flex-col gap-1.5" : "flex flex-col gap-1.5 border-t pt-3"}>
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {children}
    </section>
  )
}

/**
 * The More button and its non-modal popover: every channel plus the glyph
 * scale. `onOpenChange` swallows outside-press and Escape so the popover
 * only closes from its own X or the trigger toggling it shut, letting map
 * interaction stay live underneath it.
 */
export function MoreEditor(props: EncodingProps) {
  const {
    sources,
    resolutions,
    onChannel,
    flowAvailable,
    flowOn,
    onFlow,
    pie,
    onPie,
    split,
    onSplit,
    scale,
    onScale,
    busColormap,
    onBusColormap,
    branchColormap,
    onBranchColormap,
  } = props
  const [open, setOpen] = useState(false)

  // The slider drags in exponent space so it reads as logarithmic. Only the
  // commit writes back, so a drag never spams history.
  const [exponent, setExponent] = useState(() => toExponent(scale))
  useEffect(() => setExponent(toExponent(scale)), [scale])

  return (
    <Popover
      open={open}
      modal={false}
      onOpenChange={(next, eventDetails) => {
        if (next) {
          setOpen(true)
          return
        }
        if (eventDetails.reason === "trigger-press" || eventDetails.reason === "close-press")
          setOpen(false)
        // Any other reason (outside-press, escape-key, focus-out, ...) is swallowed,
        // the popover stays open so map interaction never closes it.
      }}
    >
      <PopoverTrigger render={<IconButton label="More" variant="ghost" size="icon-sm" />}>
        <SlidersHorizontal />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 gap-3 p-3.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">Encoding</span>
          <IconButton label="Close" size="icon-sm" variant="ghost" onClick={() => setOpen(false)}>
            <X className="size-3.5" />
          </IconButton>
        </div>

        <EditorSection title="Buses" first>
          <ChannelPickerTrigger
            channel="size"
            sources={sources}
            resolutions={resolutions}
            onChannel={onChannel}
          />
          <SwitchRow
            label="Per-carrier pies"
            checked={pie}
            onCheckedChange={onPie}
            disabled={!pieApplicable(resolutions.size)}
          />
          <SwitchRow
            label="Split +/-"
            checked={split}
            onCheckedChange={onSplit}
            disabled={!splitApplicable(resolutions.size)}
          />
          <div className="flex items-center gap-2">
            <ChannelPickerTrigger
              channel="buscolor"
              sources={sources}
              resolutions={resolutions}
              onChannel={onChannel}
            />
            {resolutions.buscolor.state === "active" && (
              <ColormapSelect label="Bus color" value={busColormap} onChange={onBusColormap} />
            )}
          </div>
        </EditorSection>

        <EditorSection title="Branches">
          <ChannelPickerTrigger
            channel="width"
            sources={sources}
            resolutions={resolutions}
            onChannel={onChannel}
          />
          <div className="flex items-center gap-2">
            <ChannelPickerTrigger
              channel="branchcolor"
              sources={sources}
              resolutions={resolutions}
              onChannel={onChannel}
            />
            {resolutions.branchcolor.state === "active" && (
              <ColormapSelect
                label="Branch color"
                value={branchColormap}
                onChange={onBranchColormap}
              />
            )}
          </div>
          {flowAvailable && (
            <SwitchRow label="Flow arrows" checked={flowOn} onCheckedChange={onFlow} />
          )}
        </EditorSection>

        <EditorSection title="Display">
          <div className="flex items-center gap-2 text-xs">
            <span className="text-muted-foreground">Glyph scale</span>
            <span className="ml-auto tabular-nums">x{formatScale(fromExponent(exponent))}</span>
            <Button
              variant="muted"
              size="xs"
              disabled={exponent === 0}
              onClick={() => {
                setExponent(0)
                onScale(1)
              }}
            >
              Reset
            </Button>
          </div>
          <Slider
            aria-label="Glyph scale"
            min={SCALE_MIN}
            max={SCALE_MAX}
            step={0.05}
            value={exponent}
            onValueChange={(v) => setExponent(v as number)}
            onValueCommitted={(v) => onScale(fromExponent(v as number))}
          />
        </EditorSection>
      </PopoverContent>
    </Popover>
  )
}
