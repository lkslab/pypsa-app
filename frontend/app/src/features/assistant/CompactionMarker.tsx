/** Divider at the end of the reply that compacted the history. */
export function CompactionMarker() {
  return (
    <div data-slot="compaction-marker" className="flex w-full flex-col gap-1 py-2">
      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <div className="h-px flex-1 bg-border" />
        <span>Context compacted</span>
        <div className="h-px flex-1 bg-border" />
      </div>
      <p className="text-center text-2xs text-muted-foreground">
        The assistant now works from a summary of the conversation before this message; the transcript above is
        unchanged.
      </p>
    </div>
  )
}
