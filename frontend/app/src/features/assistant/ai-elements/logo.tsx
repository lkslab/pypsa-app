import type { ReactNode } from "react"
import { cn } from "@/lib/utils"
import { BARS, DOTS, DOT_R } from "./logo-shapes"

/** The app logo (`public/favicon.svg`) inline, so the thinking animations can
 * drive its parts. `children` draw on top, in the same viewBox. */
function Logo({ className, children }: { className?: string; children?: ReactNode }) {
  return (
    <svg
      viewBox="0 0 450 450"
      aria-hidden="true"
      data-slot="logo"
      className={cn("overflow-visible", className)}
    >
      <g data-slot="logo-bars" fill="#d10a49">
        {BARS.map((d) => (
          <path key={d} d={d} />
        ))}
      </g>
      <g data-slot="logo-dots">
        {DOTS.map(({ cx, cy, fill }) => (
          <circle key={fill} cx={cx} cy={cy} r={DOT_R} fill={fill} />
        ))}
      </g>
      {children}
    </svg>
  )
}

/** The logo at rest, captioned while `thinking`, for reduced motion. */
function StillLogo({ thinking }: { thinking: boolean }) {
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

export { Logo, StillLogo }
