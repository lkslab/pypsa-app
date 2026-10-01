import { useState, type AnimationEvent, type CSSProperties } from "react"
import { flushSync } from "react-dom"
import { useReducedMotion } from "@/hooks/use-reduced-motion"
import { cn } from "@/lib/utils"
import { Logo } from "./logo"
import { GEOMETRY, stairsPath } from "./thinking-geometry"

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

/**
 * The reply logo, rolling up stairs while `thinking`. Once `thinking` drops it
 * finishes the current step, lands upright and rests. A turn that mounts
 * without thinking starts at rest.
 */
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
    if (phase === "enter") advance(thinking ? "loop" : "landing", 1)
    else if (phase === "landing") advance("rest", step)
  }

  const onIteration = (e: AnimationEvent) => {
    if (e.target !== e.currentTarget || phase !== "loop") return
    advance(thinking ? "loop" : "landing", step + 1)
  }

  const rolling = phase !== "rest"
  // The stairs hold their landed pose while they fade out at rest.
  const stairsPhase = rolling ? phase : "landing"
  const vars = { "--tl-r": `${R}px` } as CSSProperties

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
          onTransitionEnd={() => !rolling && setStairs(false)}
        >
          <svg
            className="block size-full"
            viewBox={`${WINDOW_LEFT} ${WINDOW_TOP} ${WINDOW.width} ${WINDOW.height}`}
          >
            <g transform={`translate(${-run * step} ${rise * step})`}>
              <path
                className={cn("fill-muted stroke-border", STAIRS_ANIMATION[stairsPhase])}
                strokeWidth={1}
                d={stairsPath(
                  Math.max(0, step - AHEAD),
                  stairsPhase === "landing" ? step : step + AHEAD,
                  stairsPhase === "landing",
                )}
              />
            </g>
          </svg>
        </span>
      )}
      <span
        className={cn("relative block size-5", rolling && TRIANGLE_ANIMATION[phase])}
        style={{ transformOrigin: `${centroid[0]}px ${centroid[1]}px` }}
        onAnimationEnd={onEnd}
        onAnimationIteration={onIteration}
      >
        <Logo className="size-5" dots={!rolling} />
      </span>
    </span>
  )
}

export { ThinkingLogo }
