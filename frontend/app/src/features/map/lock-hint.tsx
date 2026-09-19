/**
 * Trailing hint on a locked picker/select entry: a lock glyph plus why it is
 * disabled. Shared by the source picker and the encoding editor so the
 * markup and wording live in one place.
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
