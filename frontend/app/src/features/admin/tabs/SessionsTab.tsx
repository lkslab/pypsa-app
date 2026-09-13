import { Loader2, Trash2 } from "lucide-react"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { ListTable, Pager, type ListColumn } from "@/components/list-controls"
import { PAGE_SIZE } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import type { AgentSessionAdminResponse } from "@/lib/api/client"
import { useAdminSessions } from "@/lib/api/queries"

// Identity and placement only — the admin listing never carries a session's
// messages, so there is nothing here to join a name onto beyond the raw ids.
const SESSION_COLUMNS: ListColumn<AgentSessionAdminResponse>[] = [
  {
    value: "project",
    label: "Project",
    cellClassName: "font-mono text-xs text-muted-foreground",
    cell: (s) => s.project_id,
  },
  {
    value: "user",
    label: "User",
    cellClassName: "font-mono text-xs text-muted-foreground",
    cell: (s) => s.user_id,
  },
  {
    value: "updated",
    label: "Updated",
    sortField: "updated_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (s) => <DateTime value={s.updated_at} />,
  },
]

/**
 * Every assistant session across every user and project. The backend's list
 * route takes no `filter_q` (pagination and sort only), so unlike its sibling
 * tabs this one offers no search box — one would silently do nothing.
 */
export function SessionsTab() {
  const { list, setList, params, toggleSort } = useListState("admin:sessions", SESSION_COLUMNS, {
    sortBy: "updated_at",
    pageSize: PAGE_SIZE,
    facets: [],
  })
  const { sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminSessions(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)

  return (
    <div className="flex flex-col gap-3 p-3">
      {isFetching && (
        <div className="flex justify-end">
          <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
        </div>
      )}
      <ListTable
        columns={SESSION_COLUMNS}
        rows={data?.data}
        isLoading={isLoading}
        error={error}
        errorLabel="sessions"
        onRetry={() => void refetch()}
        primaryHeader="Name"
        primarySortField="name"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(s) => s.id}
        renderPrimaryCell={(s) => <span className="truncate font-medium">{s.name}</span>}
        rowMenu={(s) => (
          <IconButton
            label="Delete session"
            size="icon"
            className="size-7"
            onClick={() => showDialog({ kind: "deleteSession", id: s.id, label: s.name })}
          >
            <Trash2 className="size-4" />
          </IconButton>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No assistant sessions on this server.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
      />
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>
          {total} session{total === 1 ? "" : "s"}
        </span>
        <Pager offset={list.offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setList({ offset: o })} />
      </div>
    </div>
  )
}
