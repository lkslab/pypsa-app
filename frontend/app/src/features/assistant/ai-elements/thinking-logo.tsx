import { useState } from "react"
import { useReducedMotion } from "@/hooks/use-reduced-motion"
import { cn } from "@/lib/utils"
import { Logo, StillLogo } from "./logo"
import { CENTROID_ORIGIN, DOTS, DOT_R } from "./logo-shapes"

type Phase = "pulse" | "spin" | "rest"

/** Between two dots' pulses: a third of the `thinking-pulse` cycle, so each dot
 * pulses alone and the third hands over to the first as the cycle starts over. */
const STAGGER_MS = 500

/** The reply logo, its dots pulsing in turn clockwise while `thinking`, like a
 * typing indicator, turning once as the answer starts. */
function ThinkingLogo({ thinking }: { thinking: boolean }) {
  const reducedMotion = useReducedMotion()
  const [phase, setPhase] = useState<Phase>(thinking ? "pulse" : "rest")
  if (thinking && phase !== "pulse") setPhase("pulse")
  // Under reduced motion there is no span to end the spin's animation, so rest directly.
  if (!thinking && phase === "pulse") setPhase(reducedMotion ? "rest" : "spin")

  if (reducedMotion) return <StillLogo thinking={thinking} />

  return (
    <span
      data-slot="thinking-logo"
      className={cn("block size-5 shrink-0", phase === "spin" && "animate-logo-spin")}
      style={{ transformOrigin: CENTROID_ORIGIN }}
      onAnimationEnd={(e) => e.target === e.currentTarget && setPhase("rest")}
      {...(thinking ? { role: "status", "aria-label": "Thinking" } : {})}
    >
      <Logo className="size-5">
        {phase !== "rest" && (
          // Fades out under the spin, settling a dot caught mid-pulse.
          <g
            data-slot="thinking-pulse"
            className={cn(
              "transition-opacity duration-200",
              phase === "pulse" ? "opacity-100" : "opacity-0",
            )}
          >
            {DOTS.map(({ cx, cy, fill }, i) => (
              <circle
                key={fill}
                cx={cx}
                cy={cy}
                r={DOT_R}
                fill={fill}
                className="animate-thinking-pulse"
                style={{
                  animationDelay: `${i * STAGGER_MS}ms`,
                  transformBox: "fill-box",
                  transformOrigin: "center",
                }}
              />
            ))}
          </g>
        )}
      </Logo>
    </span>
  )
}

export { ThinkingLogo }
