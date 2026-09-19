/**
 * The Size/Width/Flow chips and the More popover: the encoding editor that
 * sits in the map toolbar. A chip's own popover is ordinary and dismissable -
 * picking a source applies immediately and closes it. The More popover is
 * non-modal and never closes on map interaction: only its header X and the
 * trigger itself (toggling it shut) close it, so it can stay open while the
 * user pans, clicks or hovers the map to see live changes.
 */
import { useEffect, useState } from "react"
import { Lock, SlidersHorizontal, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import type { MapSourcesResponse } from "@/lib/api/client"
import { cn } from "@/lib/utils"
import {
  channelLabel,
  pickerGroups,
  pieApplicable,
  splitApplicable,
  type Channel,
  type ChannelResolution,
  type SourceRef,
} from "./encoding"
import { SourcePicker } from "./picker"

export interface EncodingProps {
  sources: MapSourcesResponse | undefined
  resolutions: Record<Channel, ChannelResolution>
  onChannel: (channel: Channel, ref: SourceRef | null) => void
  pie: boolean
  onPie: (v: boolean) => void
  split: boolean
  onSplit: (v: boolean) => void
  scale: number
  onScale: (s: number) => void
}

/** The three channels this phase exposes a picker for, bus/branch color stay disabled (phase 3). */
type PickerChannel = "size" | "width" | "flow"

const CHANNEL_LABEL: Record<PickerChannel, string> = { size: "Size", width: "Width", flow: "Flow" }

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
 * resolved source's label once one is chosen and a lock glyph when it needs
 * a solve. Its own popover is ordinary - picking a source applies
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
  const locked = res.state === "locked"
  const value = res.state === "locked" || res.state === "active" ? res.ref : null

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            variant="outline"
            size="sm"
            className={cn("h-7 gap-1.5 rounded-full px-2.5 text-xs font-normal", label === null && "text-muted-foreground")}
          />
        }
      >
        {CHANNEL_LABEL[channel]}
        {label !== null && <span>{" – "}{label}</span>}
        {locked && <Lock className="size-3" aria-label="needs a solve" />}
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

/** The Size, Width and Flow chips, directly editable in the toolbar. */
export function EncodingChips(props: Pick<EncodingProps, "sources" | "resolutions" | "onChannel">) {
  return (
    <div className="flex items-center gap-1.5">
      <ChannelPickerTrigger channel="size" {...props} />
      <ChannelPickerTrigger channel="width" {...props} />
      <ChannelPickerTrigger channel="flow" {...props} />
    </div>
  )
}

/** A disabled row for a channel that isn't editable yet (bus/branch color, phase 3). */
function DisabledRow({ label }: { label: string }) {
  return (
    <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
      <span>{label}</span>
      <span>Arrives with by-value coloring</span>
    </div>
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
  disabled: boolean
}) {
  return (
    <label className="flex items-center justify-between gap-2 py-0.5 pl-2 text-xs text-muted-foreground">
      {label}
      <Switch size="sm" checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} />
    </label>
  )
}

/**
 * The More button and its non-modal popover: every channel plus the glyph
 * scale. `onOpenChange` swallows outside-press and Escape so the popover
 * only closes from its own X or the trigger toggling it shut, letting map
 * interaction stay live underneath it.
 */
export function MoreEditor(props: EncodingProps) {
  const { sources, resolutions, onChannel, pie, onPie, split, onSplit, scale, onScale } = props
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
        if (eventDetails.reason === "trigger-press" || eventDetails.reason === "close-press") setOpen(false)
        // Any other reason (outside-press, escape-key, focus-out, ...) is swallowed,
        // the popover stays open so map interaction never closes it.
      }}
    >
      <PopoverTrigger render={<IconButton label="More" variant="ghost" size="icon-sm" />}>
        <SlidersHorizontal />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80">
        <div className="mb-1 flex items-center justify-between gap-2">
          <span className="text-sm font-medium">Encoding</span>
          <IconButton label="Close" size="icon-sm" variant="ghost" onClick={() => setOpen(false)}>
            <X className="size-3.5" />
          </IconButton>
        </div>

        <div className="flex flex-col gap-1">
          <ChannelPickerTrigger channel="size" sources={sources} resolutions={resolutions} onChannel={onChannel} />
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
        </div>

        <DisabledRow label="Bus color" />

        <ChannelPickerTrigger channel="width" sources={sources} resolutions={resolutions} onChannel={onChannel} />

        <DisabledRow label="Branch color" />

        <ChannelPickerTrigger channel="flow" sources={sources} resolutions={resolutions} onChannel={onChannel} />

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
  )
}
