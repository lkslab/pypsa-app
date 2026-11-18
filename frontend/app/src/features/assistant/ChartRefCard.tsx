/** A figure the agent placed on a board: a link to it in Results, which focuses the entry on a plain click. */
import { BarChart3 } from "lucide-react"
import { Link } from "react-router"
import { EmbedCard } from "@/components/embed-card"
import { boardScopeKey, requestBoardFocus } from "@/features/boards"
import type { ChartRefPart } from "@/lib/api/types"
import { tabHref } from "@/workspace"

export function ChartRefCard({ part }: { part: ChartRefPart }) {
  const href = tabHref(
    { kind: "network", projectId: part.project_id, path: part.scope_id },
    { section: "results" },
  )
  return (
    <EmbedCard className="w-fit max-w-sm text-xs">
      <Link
        to={href}
        className="flex items-start gap-2 p-2"
        onClick={(e) => {
          const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
          if (plain) requestBoardFocus(boardScopeKey(part.scope_kind, part.scope_id), part.entry_id)
        }}
      >
        <BarChart3 className="mt-0.5 size-3.5 shrink-0" />
        <span className="min-w-0">
          <span className="block font-medium">{part.title}</span>
          {part.gist && (
            <span className="line-clamp-2 block text-muted-foreground">{part.gist}</span>
          )}
          <span className="sr-only">Open in Results</span>
        </span>
      </Link>
    </EmbedCard>
  )
}
