/**
 * The one persistent top row for every entity detail view (network, run, report).
 * It fixes the header grammar (height, padding, border, background) so surfaces
 * stop inventing their own. Identity content sits left, an optional actions
 * cluster (the LensToggle on lens surfaces) pins right.
 */
import type { ReactNode } from "react"
import { cn } from "@/lib/utils"

export function IdentityBar({
  children,
  actions,
  className,
}: {
  children: ReactNode
  actions?: ReactNode
  className?: string
}) {
  return (
    <div
      className={cn(
        "flex h-9 shrink-0 items-center gap-2 border-b bg-background px-3",
        className,
      )}
    >
      {children}
      {actions && <div className="ml-auto flex items-center gap-1">{actions}</div>}
    </div>
  )
}
