import { Loader2, Server, Trash2 } from "lucide-react"
import { useNavigate } from "react-router"
import { Empty, EmptyDescription, EmptyHeader } from "@/components/ui/empty"
import { FacetFilter, ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody, PAGE_SIZE } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { humanize } from "@/lib/format"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import type { RunSummary } from "@/lib/api/client"
import { useAdminRuns } from "@/lib/api/queries"
import { RunStatusBadge } from "@/components/run-status"
import { projectPath } from "@/lib/open"

const RUN_COLUMNS: ListColumn<RunSummary>[] = [
  { value: "status", label: "Status", cell: (r) => <RunStatusBadge status={r.status} /> },
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (r) => r.owner.username },
  { value: "backend", label: "Backend", cellClassName: "text-sm", cell: (r) => r.backend.name },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => <DateTime value={r.created_at} />,
  },
]

export function RunsTab() {
  const navigate = useNavigate()
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "admin:runs",
    RUN_COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["status", "backend"] },
  )
  const { status, backend, sortBy, sortDir } = list
  const { data, isLoading, isFetching, error, refetch } = useAdminRuns(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(list.offset, total, isLoading, setList)
  const statusOptions = (data?.meta.statuses ?? []).map((s) => ({ value: s, label: humanize(s) }))
  const backendOptions = (data?.meta.backends ?? []).map((b) => ({ value: b.id, label: b.name }))

  return (
    <ListBody
      list={list}
      setList={setList}
      filtered={filtered}
      clearFilters={clearFilters}
      total={total}
      noun="run"
      searchPlaceholder="Search runs…"
      facets={
        <>
          <FacetFilter
            title="Status"
            options={statusOptions}
            selected={status}
            onChange={(v) => setList({ status: v, offset: 0 })}
          />
          <FacetFilter
            title="Backend"
            icon={Server}
            options={backendOptions}
            selected={backend}
            onChange={(v) => setList({ backend: v, offset: 0 })}
          />
        </>
      }
      trailing={isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
    >
      <ListTable
        columns={visibleColumns}
        rows={data?.data}
        isLoading={isLoading}
        error={error}
        errorLabel="runs"
        onRetry={() => void refetch()}
        primaryHeader="Workflow"
        primarySortField="workflow"
        sortBy={sortBy}
        sortDir={sortDir}
        onSort={toggleSort}
        rowKey={(r) => r.id}
        onRowClick={(r) => navigate(projectPath(r.project_id, { kind: "run", runId: r.id }))}
        renderPrimaryCell={(r) => (
          <button
            className="max-w-72 truncate font-medium hover:underline"
            onClick={() => navigate(projectPath(r.project_id, { kind: "run", runId: r.id }))}
          >
            {r.workflow}
          </button>
        )}
        rowMenu={(r) => (
          <IconButton
            label="Delete run"
            size="icon"
            className="size-7"
            onClick={() => showDialog({ kind: "deleteRun", id: r.id, label: r.workflow, admin: true })}
          >
            <Trash2 className="size-4" />
          </IconButton>
        )}
        empty={
          <Empty className="border-0 py-0">
            <EmptyHeader>
              <EmptyDescription>No runs on this server.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        }
        filteredEmpty={
          filtered ? (
            <Empty className="border-0 py-0">
              <EmptyHeader>
                <EmptyDescription>No runs match this filter.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : undefined
        }
      />
    </ListBody>
  )
}
