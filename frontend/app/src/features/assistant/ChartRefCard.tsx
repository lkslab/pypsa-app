/**
 * A `chart-ref` chat part (lkslab/pypsa-app#495, #496): the agent or the
 * figure ranker put a chart on a board, and the chat shows a compact card,
 * title and gist, rather than the chart itself. It is a link to the board's
 * section (a network's Results, a run's or planned run's Inputs), so a middle
 * click still works; a plain click asks the board to scroll to the entry,
 * opens the tab in the workspace when its project is the active one, and
 * navigates to the address otherwise.
 */
import type { MouseEvent } from "react"
import { useNavigate } from "react-router"
import { ChartColumn } from "lucide-react"
import type { ChartRefPart } from "@/lib/api/client"
import { postSeen } from "@/lib/api/queries"
import { SECTION_LABELS, scopeSection, scopeTab } from "@/lib/board-scope"
import { projectPath } from "@/lib/open"
import { requestBoardFocus } from "@/stores/board-focus"
import { openTab, setFocusedTabState, useTabStore } from "@/stores/tabs"

export function ChartRefCard({ part }: { part: ChartRefPart }) {
  const navigate = useNavigate()
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const scope = { kind: part.scope_kind, id: part.scope_id }
  const tab = scopeTab(scope)
  const section = scopeSection(scope)
  // A planned run's tab has one section, so its address carries none.
  const href =
    scope.kind === "planned"
      ? projectPath(part.project_id, tab)
      : `${projectPath(part.project_id, tab)}?section=${section}`

  const open = (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault()
    requestBoardFocus(scope, part.entry_id)
    postSeen(part.project_id, part.entry_id, "opened_from_chat")
    if (activeProjectId === part.project_id) {
      openTab(tab)
      if (scope.kind !== "planned") setFocusedTabState({ section })
    } else {
      navigate(href)
    }
  }

  return (
    <a
      href={href}
      onClick={open}
      className="flex w-fit max-w-sm items-start gap-2 rounded-lg border border-border bg-card p-2 text-foreground no-underline hover:bg-list-item-hover"
    >
      <ChartColumn className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
      <span className="flex min-w-0 flex-col">
        <span className="text-sm font-medium">{part.title}</span>
        {part.gist && <span className="line-clamp-2 text-xs text-muted-foreground">{part.gist}</span>}
        <span className="sr-only">{`Open in ${SECTION_LABELS[section] ?? "Inputs"}`}</span>
      </span>
    </a>
  )
}
