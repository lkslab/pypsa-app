import { Separator } from "@/components/ui/separator"

/** Divider at the end of the reply that compacted the history. */
export function CompactionMarker() {
  return (
    <div data-slot="compaction-marker" className="flex w-full flex-col gap-1 py-2">
      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <Separator className="flex-1" />
        <span className="font-medium">Context compacted</span>
        <Separator className="flex-1" />
      </div>
      <p className="text-2xs text-muted-foreground">
        The assistant now works from a summary of the conversation before this message; the transcript above is
        unchanged.
      </p>
    </div>
  )
}
