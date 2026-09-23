/**
 * The map lens' docked time strip, a single-point bucket scrubber. Data
 * props only, no query wiring - MapView owns the axis and selection state
 * and drives it through onChange/onCommit.
 */
import { useLayoutEffect, useRef, useState, type JSX } from "react"
import { Lock, Pause, Play } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  bucketLabel,
  bucketStarts,
  densityText,
  offeredSteps,
  STEP_LABEL,
  tickLayout,
  type Axis,
  type Step,
  type TickLayout,
  type TimeSelection,
} from "./time"

export const PLAY_INTERVAL_MS = 500

/** Fallback track width when the container hasn't been measured yet (e.g. jsdom, whose `clientWidth` is always 0). */
const FALLBACK_WIDTH = 600
const TRACK_HEIGHT = 32
const BASELINE_Y = TRACK_HEIGHT / 2
const TICK_LEN = 10

function clamp(value: number, lo: number, hi: number): number {
  return Math.min(Math.max(value, lo), hi)
}

/** The fraction (0-1) along the axis for a single position, clamped to the axis span. */
function fracOf(time: number, axis: Axis): number {
  return clamp((time - axis.start) / (axis.end - axis.start), 0, 1)
}

/** One tick/band layer, individual ticks above (`bucket`) or below (`snapshot`) the baseline, or a single density band once ticks would sit too close together. */
function TickLayer({ layout, kind, width }: { layout: TickLayout; kind: "bucket" | "snapshot"; width: number }) {
  const above = kind === "bucket"
  const y1 = above ? BASELINE_Y - TICK_LEN : BASELINE_Y
  const y2 = above ? BASELINE_Y : BASELINE_Y + TICK_LEN
  if (layout.kind === "band") {
    return <rect data-band={kind} x={0} y={y1} width={width} height={TICK_LEN} className="fill-muted-foreground/20" />
  }
  return (
    <>
      {layout.x.map((f, i) => (
        <line
          key={i}
          data-tick={kind}
          x1={f * width}
          x2={f * width}
          y1={y1}
          y2={y2}
          className="stroke-muted-foreground/40"
        />
      ))}
    </>
  )
}

export function TimeStrip(props: {
  axis: Axis | null
  value: TimeSelection
  /** Live, on every drag move, arrow key, play tick, toggle change. */
  onChange: (sel: TimeSelection) => void
  /** Drag end, key release, pause, play reaching the last bucket, toggle change. */
  onCommit: (sel: TimeSelection) => void
  locked: boolean
}): JSX.Element | null {
  const { axis, value, onChange, onCommit, locked } = props

  const [playing, setPlaying] = useState(false)
  const [width, setWidth] = useState(FALLBACK_WIDTH)
  const containerRef = useRef<HTMLDivElement>(null)

  // Keyed on the props gating the locked/no-axis early returns below, since
  // the container only mounts past them. A ResizeObserver, not a window
  // listener, also catches container-only size changes.
  useLayoutEffect(() => {
    const el = containerRef.current
    if (!el) return
    const measure = () => setWidth(el.clientWidth || FALLBACK_WIDTH)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [locked, axis])

  // Refs so the playback interval and the keyboard/pointer commit handlers
  // always read the latest callbacks and pending index without tearing the
  // interval down and rebuilding it every tick.
  const onChangeRef = useRef(onChange)
  onChangeRef.current = onChange
  const onCommitRef = useRef(onCommit)
  onCommitRef.current = onCommit
  const pendingIndexRef = useRef(value.index)
  pendingIndexRef.current = value.index

  const starts = axis ? bucketStarts(axis, value.step) : []
  const n = starts.length
  // A boolean dep, not the axis object itself, so a refetch that yields a
  // fresh-but-equal axis does not tear the interval down mid-countdown.
  const hasAxis = axis !== null

  useLayoutEffect(() => {
    if (!playing || !hasAxis || value.step === "all" || n <= 1) return
    const id = setInterval(() => {
      const current = pendingIndexRef.current
      if (current >= n - 1) {
        setPlaying(false)
        return
      }
      const next: TimeSelection = { step: value.step, index: current + 1 }
      pendingIndexRef.current = next.index
      onChangeRef.current(next)
      if (next.index >= n - 1) {
        setPlaying(false)
        onCommitRef.current(next)
      }
    }, PLAY_INTERVAL_MS)
    return () => clearInterval(id)
  }, [playing, hasAxis, value.step, n])

  if (locked) {
    return (
      <div className="flex shrink-0 items-center gap-2 border-t bg-background px-3 py-2 text-xs text-muted-foreground">
        <Lock className="size-3.5 shrink-0" />
        <span>Time needs a solve. The chosen source draws dispatch results.</span>
      </div>
    )
  }

  if (!axis) return null

  const onToggleChange = (values: string[]) => {
    const step = values[0] as Step | undefined
    if (!step) return
    setPlaying(false)
    const next: TimeSelection = { step, index: 0 }
    pendingIndexRef.current = 0
    onChange(next)
    onCommit(next)
  }

  const onSliderChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setPlaying(false)
    const index = Number(e.currentTarget.value)
    pendingIndexRef.current = index
    onChange({ step: value.step, index })
  }

  const onSliderKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    let delta = 0
    if (e.key === "ArrowRight" || e.key === "ArrowUp") delta = 1
    else if (e.key === "ArrowLeft" || e.key === "ArrowDown") delta = -1
    else return
    e.preventDefault()
    setPlaying(false)
    const index = clamp(value.index + delta, 0, n - 1)
    pendingIndexRef.current = index
    onChange({ step: value.step, index })
  }

  const commitPending = () => {
    onCommit({ step: value.step, index: pendingIndexRef.current })
  }

  /** Commits on release of the arrow keys `onSliderKeyDown` handles - a Tab
   * landing focus on the slider must not commit a selection nobody chose. */
  const onSliderKeyUp = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowRight" || e.key === "ArrowUp" || e.key === "ArrowLeft" || e.key === "ArrowDown") {
      commitPending()
    }
  }

  const label = bucketLabel(value.step, starts[value.index] ?? axis.start, axis.datetime)
  const showsBuckets = value.step !== "all"
  const bucketLayout = showsBuckets ? tickLayout(starts, axis, width) : null
  const snapshotLayout = tickLayout(axis.snapshots, axis, width)
  const currentX = showsBuckets ? fracOf(starts[value.index] ?? axis.start, axis) * width : 0

  return (
    <div className="flex shrink-0 flex-col border-t bg-background">
      <div className="flex flex-wrap items-center gap-3 px-3 pt-2 text-xs">
        <ToggleGroup variant="outline" spacing={0} size="sm" value={[value.step]} onValueChange={onToggleChange}>
          {offeredSteps(axis).map((step) => (
            <ToggleGroupItem key={step} value={step} aria-label={STEP_LABEL[step]}>
              {STEP_LABEL[step]}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        <span className="flex items-center gap-3">
          <span className="font-mono">{label}</span>
          {showsBuckets && (
            <span className="font-mono">
              {value.index + 1} / {n}
            </span>
          )}
        </span>
        <span className="text-muted-foreground">{densityText(axis)}</span>
      </div>
      <div className="flex items-center gap-2 px-3 py-2">
        <IconButton
          label={playing ? "Pause" : "Play"}
          onClick={() => {
            if (playing) {
              setPlaying(false)
              commitPending()
              return
            }
            // Starting from the last bucket has nowhere to advance to - wrap
            // to the first one instead of ticking once and immediately
            // stopping again.
            if (pendingIndexRef.current >= n - 1) {
              const next: TimeSelection = { step: value.step, index: 0 }
              pendingIndexRef.current = 0
              onChange(next)
            }
            setPlaying(true)
          }}
          disabled={value.step === "all" || n <= 1}
        >
          {playing ? <Pause /> : <Play />}
        </IconButton>
        <div
          ref={containerRef}
          className="relative h-8 min-w-32 flex-1 rounded-sm has-focus-visible:ring-2 has-focus-visible:ring-ring/50"
        >
          <svg
            data-slot="time-track"
            width={width}
            height={TRACK_HEIGHT}
            className="absolute inset-0 overflow-visible"
          >
            {bucketLayout && <TickLayer layout={bucketLayout} kind="bucket" width={width} />}
            <TickLayer layout={snapshotLayout} kind="snapshot" width={width} />
            <line x1={0} x2={width} y1={BASELINE_Y} y2={BASELINE_Y} className="stroke-border" />
            {showsBuckets && (
              <>
                <line
                  x1={0}
                  x2={currentX}
                  y1={BASELINE_Y}
                  y2={BASELINE_Y}
                  className="stroke-primary"
                  strokeWidth={2}
                />
                <circle
                  data-current
                  cx={currentX}
                  cy={BASELINE_Y}
                  r={5}
                  className="fill-primary"
                />
              </>
            )}
          </svg>
          {showsBuckets && (
            <input
              type="range"
              min={0}
              max={n - 1}
              step={1}
              value={value.index}
              aria-label="Time"
              aria-valuetext={label}
              className="absolute inset-0 z-10 h-full w-full cursor-pointer opacity-0 outline-none"
              onChange={onSliderChange}
              onKeyDown={onSliderKeyDown}
              onKeyUp={onSliderKeyUp}
              onPointerUp={commitPending}
            />
          )}
        </div>
      </div>
    </div>
  )
}
