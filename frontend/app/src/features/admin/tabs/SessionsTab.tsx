import { Loader2, MoreHorizontal, Trash2 } from "lucide-react"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody, PAGE_SIZE } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/components/use-list-state"
import type { AgentSessionAdminResponse } from "@/lib/api/client"
import { useAdminSessions } from "@/lib/api/queries"

// Only ids, not names, come back for project and user, so the columns show them raw.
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

export function SessionsTab() {
  const { list, setList, params, toggleSort, filtered, clearFilters } = useListState(
    "admin:sessions",
    SESSION_COLUMNS,
    { sortBy: "updated_at", pageSize: PAGE_SIZE, facets: [] },
  )
  const { sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminSessions(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun="session"
      searchPlaceholder="Search sessions…"
      trailing={isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
    >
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
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label="Session actions" size="icon" className="size-7" />}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                variant="destructive"
                onClick={() =>
                  showDialog({ kind: "deleteSession", id: s.id, label: s.name, admin: true })
                }
              >
                <Trash2 className="size-4" />
                Delete session
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyTitle>No assistant sessions</EmptyTitle>
              <EmptyDescription>Sessions appear once someone starts a chat in a project.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No sessions match this filter.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : undefined
        }
      />
    </ListBody>
  )
}
