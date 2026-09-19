/**
 * Trailing hint on a locked picker entry: a lock glyph plus why it is
 * disabled. Only the source picker imports it today; the chip's own lock
 * glyph is small enough to render inline instead.
 */
import { Lock } from "lucide-react"

export function LockedHint() {
  return (
    <span className="ml-auto flex items-center gap-1 pl-4 text-xs text-muted-foreground">
      <Lock className="size-3" />
      needs a solve
    </span>
  )
}
