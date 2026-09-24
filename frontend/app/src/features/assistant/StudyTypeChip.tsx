/**
 * The selected study type as a chip in the composer toolbar: its icon and
 * label, plus a clear button while the choice can still change (before the
 * first send). Without `onClear` it is the read-only form a started session
 * shows. An id this build does not know renders nothing.
 */
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { studyType } from "./study-types"

export function StudyTypeChip({ id, onClear }: { id: string; onClear?: () => void }) {
  const type = studyType(id)
  if (!type) return null
  const Icon = type.icon
  return (
    <span
      data-slot="study-type-chip"
      className={cn(
        "inline-flex h-8 w-fit items-center gap-1.5 rounded-md border bg-card pl-2 text-xs",
        !onClear && "pr-2",
      )}
    >
      <Icon className="size-3.5 text-muted-foreground" aria-hidden="true" />
      <span className="whitespace-nowrap">{type.label}</span>
      {onClear && (
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-label="Clear study type"
          className="mr-0.5 rounded-sm"
          onClick={onClear}
        >
          <X />
        </Button>
      )}
    </span>
  )
}
