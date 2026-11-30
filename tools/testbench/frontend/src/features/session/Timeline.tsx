/**
 * The session page's left rail, one entry per turn, and the three
 * study snapshot chips pinned at the foot (from `useArtifacts`).
 */
import { Badge } from "@/components/ui/badge"
import type { StudySnapshot, Turn } from "@/lib/api/client"
import { cn } from "@/lib/utils"

interface TimelineProps {
  turns: Turn[]
  selectedMessageId: string | undefined
  onSelect: (messageId: string) => void
  snapshots: StudySnapshot[] | undefined
}

/** The first line of `text`, or `undefined` for empty/absent text. */
function firstLine(text: string | null): string | undefined {
  const line = text?.split("\n", 1)[0]?.trim()
  return line ? line : undefined
}

/** "1200" -> "1.2s". Missing wall time renders as "–". */
function formatWallMs(ms: number | null): string {
  if (ms === null) return "–"
  return `${(ms / 1000).toFixed(1)}s`
}

function stageDotClassName(snapshot: StudySnapshot): string {
  if ((snapshot.review_findings ?? []).length > 0 || snapshot.dry_run_ok === false) return "bg-destructive"
  if (snapshot.dry_run_ok === true) return "bg-success"
  return "bg-muted-foreground/40"
}

function stageLabel(snapshot: StudySnapshot): string {
  const count = (snapshot.review_findings ?? []).length
  const state = snapshot.dry_run_ok == null ? "no review" : `${count} finding${count === 1 ? "" : "s"}`
  return `${snapshot.stage}: ${state}`
}

export function Timeline({ turns, selectedMessageId, onSelect, snapshots }: TimelineProps) {
  return (
    <aside className="flex max-h-44 w-full shrink-0 flex-col border-b border-border md:max-h-none md:w-64 md:border-r md:border-b-0">
      <div className="relative min-h-0 flex-1">
        <div className="h-full overflow-auto">
        {turns.map((turn) => (
          <button
            key={turn.message_id}
            type="button"
            onClick={() => onSelect(turn.message_id)}
            data-selected={turn.message_id === selectedMessageId ? "" : undefined}
            className="flex w-full flex-col gap-1 border-b border-border px-3 py-2 text-left hover:bg-muted/50 data-selected:bg-muted"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-1.5">
                {turn.error && (
                  <span className="size-1.5 shrink-0 rounded-full bg-destructive" aria-label="turn errored" />
                )}
                <span className="text-xs font-medium text-muted-foreground capitalize">{turn.kind}</span>
              </div>
              <span className="shrink-0 text-xs text-muted-foreground">{formatWallMs(turn.wall_ms)}</span>
            </div>
            <p className="truncate text-sm">
              {firstLine(turn.user_text) ?? <span className="text-muted-foreground italic">no user text</span>}
            </p>
            <div className="flex flex-wrap items-center gap-1">
              {turn.tool_calls > 0 && (
                <Badge variant="outline">
                  {turn.tool_calls} tool{turn.tool_calls === 1 ? "" : "s"}
                </Badge>
              )}
              <Badge variant="outline" className="font-mono">
                {turn.usage.input_tokens}/{turn.usage.output_tokens}
              </Badge>
              {turn.bundle_submitted && <Badge variant="secondary">bundle</Badge>}
            </div>
          </button>
        ))}
        </div>
        <div className="pointer-events-none absolute inset-x-0 bottom-0 h-6 bg-linear-to-t from-background to-transparent md:hidden" />
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-1.5 border-t border-border px-3 py-2">
        {(snapshots ?? []).map((snapshot) => (
          <Badge key={snapshot.stage} variant="outline" title={stageLabel(snapshot)} className="gap-1.5">
            <span className={cn("size-1.5 shrink-0 rounded-full", stageDotClassName(snapshot))} />
            {snapshot.stage}
          </Badge>
        ))}
      </div>
    </aside>
  )
}
