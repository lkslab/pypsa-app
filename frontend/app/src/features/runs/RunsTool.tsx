import { useMemo, useState } from "react"
import { MoreHorizontal, Plus } from "lucide-react"
import { ScrollArea } from "@/components/ui/scroll-area"
import { SearchInput } from "@/components/list-controls"
import { ErrorState, TitleAction } from "@/components/list-rows"
import { useAuth } from "@/stores/auth"
import { buildFilterQ, useRuns } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { useDebounced } from "@/lib/use-debounced"
import { cn } from "@/lib/utils"
import { showDialog } from "@/stores/dialogs"
import { openTab, useFocusedTab } from "@/stores/tabs"
import { RunStatusBadge, RunStatusDot } from "./status"

// no paging — the tool shows the 50 newest runs, search narrows them.
// Anything more (filters, columns, cancelling) belongs on the Runs tab.
const LIMIT = 50

/** Dock header actions for the runs tool. */
export function RunsToolActions() {
  // Matches the networks and reports tools: a write the demo would reject is
  // disabled here rather than failing after the form is filled in.
  const { readOnly } = useAuth()
  return (
    <>
      <TitleAction
        label="New run"
        icon={Plus}
        disabled={readOnly}
        onClick={() => showDialog({ kind: "newRun" })}
      />
      <TitleAction label="Show all runs" icon={MoreHorizontal} onClick={() => openTab({ kind: "runs" })} />
    </>
  )
}

/**
 * Runs at a glance in whatever dock holds it. What is running, what just
 * finished, one click away from the run's tab. The Runs tab is the manager.
 */
export default function RunsTool() {
  const { runsEnabled, mode } = useAuth()
  const activeTab = useFocusedTab()
  const activeId = activeTab?.desc.kind === "run" ? activeTab.desc.runId : undefined
  const [search, setSearch] = useState("")
  const debouncedSearch = useDebounced(search, 300)

  const params = useMemo(
    () => ({
      limit: LIMIT,
      sort_by: "created_at",
      sort_dir: "desc" as const,
      filter_q: buildFilterQ(debouncedSearch, {}),
    }),
    [debouncedSearch],
  )
  const { data, isLoading, error, refetch } = useRuns(params, runsEnabled && mode !== "loading")

  if (mode === "loading") return null
  if (!runsEnabled) {
    return <div className="px-3 py-4 text-[13px] text-muted-foreground">Runs are not enabled on this server.</div>
  }

  const runs = data?.data ?? []

  return (
    <div className="@container flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-1 px-3 py-1.5">
        <SearchInput
          className="min-w-0 flex-1"
          inputClassName="h-7 text-[13px]"
          placeholder="Search runs…"
          value={search}
          onChange={setSearch}
        />
      </div>

      <ScrollArea className="min-h-0 flex-1">
        {isLoading && <div className="px-3 py-4 text-[13px] text-muted-foreground">Loading…</div>}
        {error && runs.length === 0 && <ErrorState error={error} className="px-3 py-4" onRetry={refetch} />}
        {!isLoading && !error && runs.length === 0 && (
          <div className="px-3 py-4 text-[13px] text-muted-foreground">
            No runs{search ? " match this search" : " yet"}.
          </div>
        )}
        {runs.map((run) => (
          <div
            key={run.id}
            role="button"
            tabIndex={0}
            // Single click previews, double click keeps the tab.
            onClick={() => openTab({ kind: "run", runId: run.id }, { preview: true })}
            onDoubleClick={() => openTab({ kind: "run", runId: run.id })}
            // The row announces itself as a button, so it has to behave like one.
            onKeyDown={(e) => {
              if (e.key !== "Enter" && e.key !== " ") return
              e.preventDefault()
              openTab({ kind: "run", runId: run.id })
            }}
            className={cn(
              "flex h-[26px] cursor-pointer items-center gap-2 px-3 text-[13px] hover:bg-list-item-hover @[22rem]:gap-3",
              run.id === activeId && "bg-accent text-accent-foreground",
            )}
          >
            <RunStatusDot status={run.status} className="@[22rem]:hidden" />
            <span className="min-w-0 flex-1 truncate">{run.workflow}</span>
            <span className="hidden @[22rem]:inline-flex">
              <RunStatusBadge status={run.status} />
            </span>
            <span className="shrink-0 whitespace-nowrap text-right text-[11px] text-muted-foreground @[22rem]:w-20">
              {formatRelative(run.created_at)}
            </span>
          </div>
        ))}
      </ScrollArea>
    </div>
  )
}
