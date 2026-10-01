import { useState, type AnimationEvent, type CSSProperties } from "react"
import { flushSync } from "react-dom"
import { useReducedMotion } from "@/hooks/use-reduced-motion"
import { cn } from "@/lib/utils"
import { Logo } from "./logo"
import { GEOMETRY, stairsLine, stairsPath } from "./thinking-geometry"

type Phase = "enter" | "loop" | "landing" | "rest"

const { centroid, R, run, rise } = GEOMETRY

/** The window the stairs show through, the canvas's 46 x 28 at 18 px scaled to
 * 20 px, centred on the logo and bottoming out at the next row of the turn. */
const WINDOW = { width: (46 * 20) / 18, height: (28 * 20) / 18 }
const WINDOW_LEFT = centroid[0] - WINDOW.width / 2
const WINDOW_TOP = 24 - WINDOW.height

const TRIANGLE_ANIMATION: Record<Exclude<Phase, "rest">, string> = {
  enter: "animate-thinking-enter",
  loop: "animate-thinking-loop",
  landing: "animate-thinking-landing",
}
const STAIRS_ANIMATION: Record<Exclude<Phase, "rest">, string> = {
  enter: "animate-stairs-enter",
  loop: "animate-stairs-loop",
  landing: "animate-stairs-landing",
}

/** Stairs drawn around the current one, enough to fill the window. */
const AHEAD = 3

/** The reply logo, rolling up stairs while `thinking`, finishing its step and landing once it drops. */
function ThinkingLogo({ thinking }: { thinking: boolean }) {
  const reducedMotion = useReducedMotion()
  const [phase, setPhase] = useState<Phase>(thinking ? "enter" : "rest")
  const [step, setStep] = useState(0)
  const [stairs, setStairs] = useState(thinking)

  if (reducedMotion) {
    return (
      <span
        className="flex items-center gap-2"
        {...(thinking ? { role: "status", "aria-label": "Thinking" } : {})}
      >
        <Logo className="size-5 shrink-0" />
        {thinking && <span className="text-xs text-muted-foreground">Thinking…</span>}
      </span>
    )
  }

  // Synchronous, so the stairs' step offset and the next animation reach the
  // same frame the finished one ends on.
  const advance = (next: Phase, nextStep: number) =>
    flushSync(() => {
      setPhase(next)
      setStep(nextStep)
    })

  const onEnd = (e: AnimationEvent) => {
    if (e.target !== e.currentTarget) return
    if (phase === "enter") advance("loop", 1)
    else if (phase === "landing") advance("rest", step)
  }

  // A landing turns 240 deg past the loops' 120 each, so it only rests in the
  // logo's own pose, colours in place, after 1, 4, 7... loops.
  const onIteration = (e: AnimationEvent) => {
    if (e.target !== e.currentTarget || phase !== "loop") return
    advance(!thinking && step % 3 === 1 ? "landing" : "loop", step + 1)
  }

  const rolling = phase !== "rest"
  // The stairs hold their landed pose while they fade out at rest.
  const stairsPhase = rolling ? phase : "landing"
  const vars = { "--tl-r": `${R}px` } as CSSProperties
  const origin = `${centroid[0]}px ${centroid[1]}px`
  // Each loop replays the same 120 deg, so the completed ones carry over here.
  const carried = rolling && step > 0 ? 120 * ((step - 1) % 3) : 0

  return (
    <span
      className="relative size-5 shrink-0"
      style={vars}
      {...(rolling ? { role: "status", "aria-label": "Thinking" } : {})}
    >
      {stairs && (
        <span
          data-slot="thinking-stairs"
          aria-hidden="true"
          className={cn(
            "pointer-events-none absolute overflow-hidden transition-opacity duration-200",
            rolling ? "opacity-100" : "opacity-0",
          )}
          style={{
            left: WINDOW_LEFT,
            top: WINDOW_TOP,
            width: WINDOW.width,
            height: WINDOW.height,
            maskImage: "linear-gradient(90deg, transparent, #000 20%, #000 80%, transparent)",
          }}
          onTransitionEnd={(e) => e.target === e.currentTarget && !rolling && setStairs(false)}
        >
          <svg
            className="block size-full"
            viewBox={`${WINDOW_LEFT} ${WINDOW_TOP} ${WINDOW.width} ${WINDOW.height}`}
          >
            <g transform={`translate(${-run * step} ${rise * step})`}>
              <g className={STAIRS_ANIMATION[stairsPhase]}>
                <path
                  className="fill-muted stroke-border"
                  strokeWidth={1}
                  d={stairsPath(Math.max(0, step - AHEAD), step, true)}
                />
                {/* Painted over the top landing and faded out once the landing
                    starts, since the landing corner sweeps through the next nose. */}
                <g
                  className={cn(
                    "transition-opacity duration-200",
                    stairsPhase === "landing" ? "opacity-0" : "opacity-100",
                  )}
                >
                  <path className="fill-muted" d={stairsPath(step, step + AHEAD, false)} />
                  <path
                    className="fill-none stroke-border"
                    strokeWidth={1}
                    d={stairsLine(step, step + AHEAD)}
                  />
                </g>
              </g>
            </g>
          </svg>
        </span>
      )}
      <span
        className={cn("relative block size-5", rolling && TRIANGLE_ANIMATION[phase])}
        style={{ transformOrigin: origin }}
        onAnimationEnd={onEnd}
        onAnimationIteration={onIteration}
      >
        <span
          className="block size-5"
          style={{ transform: `rotate(${carried}deg)`, transformOrigin: origin }}
        >
          <Logo className="size-5" />
        </span>
      </span>
    </span>
  )
}

export { ThinkingLogo }
