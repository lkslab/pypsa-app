/**
 * The map lens' docked time strip: a play/pause control, the range slider
 * and its labels. Data props only, no query wiring - MapView owns the
 * horizon, step and range state and drives it through onRange.
 */
import { useEffect, useRef, useState } from "react"
import { Lock, Pause, Play } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Slider } from "@/components/ui/slider"
import type { MapHorizon } from "@/lib/api/client"
import { advance, describeStep, horizonSpan, labelAt, snapRange, STEP_HOURS, type Range, type Step } from "./time"

const PLAY_INTERVAL_MS = 500

export function TimeStrip(props: {
  horizon: MapHorizon | null
  datetime: boolean
  step: Step
  range: Range
  onRange: (r: Range) => void
  locked: boolean
  loading: boolean
}) {
  const { horizon, datetime, step, range, onRange, locked, loading } = props

  const [local, setLocal] = useState<Range>(range)
  const [playing, setPlaying] = useState(false)

  // The slider tracks the committed range except mid-drag, when it tracks
  // the drag itself (see onValueChange below).
  useEffect(() => {
    setLocal({ start: range.start, end: range.end })
  }, [range.start, range.end])

  // Refs so the playback interval always reads the latest range and callback
  // without tearing the interval down and rebuilding it every tick.
  const rangeRef = useRef(range)
  rangeRef.current = range
  const onRangeRef = useRef(onRange)
  onRangeRef.current = onRange

  useEffect(() => {
    if (!playing || !horizon) return
    const span = horizonSpan(horizon, datetime)
    const id = setInterval(() => {
      onRangeRef.current(advance(rangeRef.current, step, span))
    }, PLAY_INTERVAL_MS)
    return () => clearInterval(id)
  }, [playing, horizon, datetime, step])

  if (!horizon) return null

  if (locked) {
    return (
      <div className="flex shrink-0 items-center gap-2 border-t bg-background px-3 py-2 text-xs text-muted-foreground">
        <Lock className="size-3.5 shrink-0" />
        <span>Time needs a solve. The Balance preset draws dispatch results.</span>
      </div>
    )
  }

  const span = horizonSpan(horizon, datetime)

  const onValueChange = (value: number | readonly number[]) => {
    setPlaying(false)
    const [start, end] = value as number[]
    setLocal({ start, end })
  }

  const onValueCommitted = (value: number | readonly number[]) => {
    const [start, end] = value as number[]
    onRange(snapRange({ start, end }, step, span))
  }

  return (
    <div className="flex shrink-0 items-center gap-3 border-t bg-background px-3 py-2">
      <IconButton label={playing ? "Pause" : "Play"} onClick={() => setPlaying((p) => !p)} disabled={loading}>
        {playing ? <Pause /> : <Play />}
      </IconButton>
      <div className="min-w-32 flex-1">
        <Slider
          min={0}
          max={span}
          step={STEP_HOURS[step]}
          minStepsBetweenValues={1}
          value={[local.start, local.end]}
          onValueChange={onValueChange}
          onValueCommitted={onValueCommitted}
        />
      </div>
      <span className="whitespace-nowrap text-xs text-muted-foreground">
        {labelAt(local.start, horizon, datetime)} – {labelAt(local.end, horizon, datetime)}
      </span>
      <span className="whitespace-nowrap text-xs text-muted-foreground">{describeStep(step)}</span>
    </div>
  )
}
