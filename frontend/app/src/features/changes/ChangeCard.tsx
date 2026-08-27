import { FileDiff } from "lucide-react"
import { Link } from "react-router"
import type { ChangeCardPart } from "@/lib/api/client"
import { projectPath } from "@/features/workspace/open"
import { useTabStore } from "@/stores/tabs"

/** At most this many file rows show, the rest fold into a "+N more" line. */
const MAX_ROWS = 5

/**
 * The turn's one-line summary of what it changed in the workflow tree. The full
 * review is one click away in the Changes tab, so the card links there. Without
 * an active project there is nowhere to send the reader, so it renders plain.
 */
export function ChangeCard({ part }: { part: ChangeCardPart }) {
  const projectId = useTabStore((s) => s.activeProjectId)
  const shown = part.files.slice(0, MAX_ROWS)
  const extra = part.files.length - shown.length

  const body = (
    <div className="flex flex-col gap-1 rounded-md border border-border p-2 text-xs">
      <div className="flex items-center gap-1.5 font-medium">
        <FileDiff className="size-3.5 shrink-0" />
        {part.files.length} {part.files.length === 1 ? "file" : "files"} changed
      </div>
      {shown.map((f) => (
        <div key={f.path} className="flex items-center justify-between gap-3">
          <span className="truncate font-mono text-muted-foreground">{f.path}</span>
          <span className="shrink-0 tabular-nums">
            <span className="text-emerald-600 dark:text-emerald-500">+{f.additions ?? 0}</span>{" "}
            <span className="text-red-600 dark:text-red-500">-{f.deletions ?? 0}</span>
          </span>
        </div>
      ))}
      {extra > 0 && <div className="text-muted-foreground">+{extra} more</div>}
    </div>
  )

  if (!projectId) return <div className="w-fit max-w-sm">{body}</div>
  return (
    <Link
      to={projectPath(projectId, { kind: "changes" })}
      className="w-fit max-w-sm transition-colors hover:border-ring [&>div]:hover:border-ring"
    >
      {body}
    </Link>
  )
}
