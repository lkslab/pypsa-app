/** A figure the agent placed on a board, linking to its entry on the scope's board. */
import { BarChart3 } from "lucide-react"
import { Link } from "react-router"
import { EmbedCard } from "@/components/embed-card"
import { boardScopeKey, requestBoardFocus, scopeTab } from "@/features/boards"
import type { ChartRefPart } from "@/lib/api/types"
import { kindOf, tabHref } from "@/workspace"

export function ChartRefCard({ part }: { part: ChartRefPart }) {
  const { desc, section } = scopeTab(part.scope_kind, part.project_id, part.scope_id)
  const href = tabHref(desc, { section })
  const label = kindOf(desc).sections.find((s) => s.id === section)?.label ?? section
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
          <span className="sr-only">Open in {label}</span>
        </span>
      </Link>
    </EmbedCard>
  )
}
