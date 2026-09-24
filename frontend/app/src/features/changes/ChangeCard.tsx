import { FileDiff } from "lucide-react"
import { EmbedCard } from "@/components/embed-card"
import type { ChangeCardPart } from "@/lib/api/client"

/** At most this many file rows show, the rest fold into a "+N more" line. */
const MAX_ROWS = 5

/** The turn's one-line summary of what it changed in the workflow tree. */
export function ChangeCard({ part }: { part: ChangeCardPart }) {
  const shown = part.files.slice(0, MAX_ROWS)
  const extra = part.files.length - shown.length

  return (
    <EmbedCard className="flex w-fit max-w-sm flex-col gap-1 p-2 text-xs">
      <div className="flex items-center gap-1.5 font-medium">
        <FileDiff className="size-3.5 shrink-0" />
        {part.files.length} {part.files.length === 1 ? "file" : "files"} changed
      </div>
      {shown.map((f) => (
        <div key={f.path} className="flex items-center justify-between gap-3">
          <span className="truncate font-mono text-muted-foreground">{f.path}</span>
          <span className="shrink-0 tabular-nums">
            <span className="text-success">+{f.additions ?? 0}</span>{" "}
            <span className="text-destructive">-{f.deletions ?? 0}</span>
          </span>
        </div>
      ))}
      {extra > 0 && <div className="text-muted-foreground">+{extra} more</div>}
    </EmbedCard>
  )
}
