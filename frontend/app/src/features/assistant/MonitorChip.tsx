import type { ReactNode } from "react"
import { Link } from "react-router"

const CHIP_CLASS =
  "inline-flex w-fit items-center gap-1.5 rounded-md border bg-card px-2 py-0.5 text-xs hover:bg-accent disabled:pointer-events-none disabled:opacity-60"

/**
 * A settled monitor's outcome as an inline chip - a run, task or subagent
 * reference in the event stream. `to` links out (a run, to its page), `onClick`
 * opens something in place (a subagent, its child session), and a chip with
 * neither is a plain span (a run whose project is not known yet, or a task
 * with nowhere to send the reader). An optional `detail` line - a failure
 * reason - stacks below the chip.
 */
export function MonitorChip({
  dot,
  name,
  label,
  duration,
  detail,
  title,
  to,
  onClick,
  disabled,
}: {
  dot: ReactNode
  name: string
  label: string
  duration?: string | null
  detail?: string | null
  title?: string
  to?: string
  onClick?: () => void
  disabled?: boolean
}) {
  const content = (
    <>
      {dot}
      <span className="font-medium">{name}</span>
      <span className="text-muted-foreground">{label}</span>
      {duration && <span className="text-muted-foreground">{duration}</span>}
    </>
  )

  const chip = to ? (
    <Link to={to} title={title} className={CHIP_CLASS}>
      {content}
    </Link>
  ) : onClick ? (
    <button type="button" title={title} disabled={disabled} onClick={onClick} className={CHIP_CLASS}>
      {content}
    </button>
  ) : (
    <span title={title} className={CHIP_CLASS}>
      {content}
    </span>
  )

  if (!detail) return chip

  return (
    <div className="flex flex-col items-center gap-0.5">
      {chip}
      <span className="line-clamp-2 text-center text-muted-foreground">{detail}</span>
    </div>
  )
}
