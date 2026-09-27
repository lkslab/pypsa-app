/**
 * The one control-row shell a tab-page section renders above its body. Fixes
 * the row's height, padding, border and text size so a section's own controls
 * (filters, pickers, counts) stop reinventing them — `children` is the left
 * cluster, `end` an optional cluster pinned right.
 */
import type { ReactNode } from "react"

export function Toolbar({ children, end }: { children?: ReactNode; end?: ReactNode }) {
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1.5 border-b bg-background px-3 py-1.5 text-xs text-muted-foreground print:hidden">
      {children}
      {end && <div className="ml-auto flex flex-wrap items-center gap-2">{end}</div>}
    </div>
  )
}
