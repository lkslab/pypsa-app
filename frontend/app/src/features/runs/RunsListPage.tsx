import { Activity, Ban, Loader2, MoreHorizontal, Play, RotateCcw, Server, Trash2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  ColumnsMenu,
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type ListColumn,
} from "@/components/list-controls"
import { Denied } from "@/components/Denied"
import { useAuth, useMayWrite } from "@/stores/auth"
import { type RunStatus, type RunSummary } from "@/lib/api/client"
import { isTerminalRun, useRuns } from "@/lib/api/queries"
import { formatRelative } from "@/lib/format"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"
import { openTab } from "@/stores/tabs"
import { RunProgress, RunStatusBadge, RUN_STATUS_LABEL } from "./status"
import { useRerun } from "./use-rerun"

const PAGE_SIZE = 25

const COLUMNS: ListColumn<RunSummary>[] = [
  { value: "status", label: "Status", cell: (r) => <RunStatusBadge status={r.status} /> },
  {
    value: "progress",
    label: "Progress",
    className: "hidden md:table-cell",
    cell: (r) => <RunProgress finished={r.jobs_finished} total={r.total_job_count} />,
  },
  {
    value: "backend",
    label: "Backend",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm",
    cell: (r) => r.backend.name,
  },
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (r) => r.owner.username },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => formatRelative(r.created_at),
  },
]

/** Disabled in the demo, where the launch would only fail on submit. */
const newRunButton = (readOnly: boolean) => (
  <Button disabled={readOnly} onClick={() => showDialog({ kind: "newRun" })}>
    <Play className="size-4" />
    New run
  </Button>
)

/** The runs manager. Every run, with everything you can do to one. */
export default function RunsListPage() {
  const { runsEnabled, mode, readOnly } = useAuth()
  const mayWrite = useMayWrite()
  const { rerun } = useRerun()

  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "list",
    COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["status", "backend"] },
  )
  const { search, offset, sortBy, sortDir, status, backend } = list
  const { data, isLoading, isFetching, error, refetch } = useRuns(params, runsEnabled && mode !== "loading")

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  // The facet and the badge name the same thing, so they read from one map.
  const statusOptions = (data?.meta.statuses ?? []).map((s) => ({
    value: s,
    label: RUN_STATUS_LABEL[s as RunStatus] ?? s,
  }))
  const backendOptions = (data?.meta.backends ?? []).map((b) => ({ value: b.id, label: b.name }))

  if (mode === "loading") return null
  if (!runsEnabled) return <Denied>Runs are not enabled on this server.</Denied>

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">Runs</h1>
            <p className="text-sm text-muted-foreground">Snakemake workflows launched on a backend.</p>
          </div>
          {newRunButton(readOnly)}
        </div>

        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <SearchInput
                className="w-56"
                inputClassName="h-8"
                placeholder="Search runs…"
                value={search}
                onChange={(v) => setList({ search: v, offset: 0 })}
              />
              <FacetFilter
                title="Status"
                icon={Activity}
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
              {filtered && (
                <Button variant="ghost" size="sm" onClick={clearFilters}>
                  <X />
                  Reset
                </Button>
              )}
              <ColumnsMenu
                columns={COLUMNS}
                hidden={list.hiddenCols}
                onChange={(v) => setList({ hiddenCols: v })}
              />
            </div>
          </div>

          <ListTable
            columns={visibleColumns}
            rows={data?.data}
            isLoading={isLoading}
            error={error}
            errorLabel="runs"
            onRetry={refetch}
            primaryHeader="Workflow"
            primarySortField="workflow"
            sortBy={sortBy}
            sortDir={sortDir}
            onSort={toggleSort}
            rowKey={(r) => r.id}
            // Single click previews, double click keeps the tab.
            onRowClick={(r) => openTab({ kind: "run", runId: r.id }, { preview: true })}
            onRowDoubleClick={(r) => openTab({ kind: "run", runId: r.id })}
            renderPrimaryCell={(r) => (
              <>
                <div className="max-w-72 truncate font-medium">{r.workflow}</div>
                <div className="truncate text-xs text-muted-foreground">
                  {r.git_sha?.slice(0, 8) ?? r.git_ref ?? "default"}
                </div>
              </>
            )}
            rowMenu={(r) =>
              mayWrite(r.owner.username) && (
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button variant="ghost" size="icon" className="size-7" />}>
                    <MoreHorizontal className="size-4" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {isTerminalRun(r.status) && !readOnly && (
                      <DropdownMenuItem onClick={() => rerun(r.id)}>
                        <RotateCcw className="size-4" />
                        Run again
                      </DropdownMenuItem>
                    )}
                    {!isTerminalRun(r.status) && (
                      <DropdownMenuItem
                        onClick={() => showDialog({ kind: "cancelRun", id: r.id, label: r.workflow })}
                      >
                        <Ban className="size-4" />
                        Cancel
                      </DropdownMenuItem>
                    )}
                    <DropdownMenuItem
                      variant="destructive"
                      onClick={() => showDialog({ kind: "deleteRun", id: r.id, label: r.workflow })}
                    >
                      <Trash2 className="size-4" />
                      Delete
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              )
            }
            filteredEmpty={
              filtered ? (
                <div className="flex flex-col items-center gap-3 text-center">
                  <p className="text-muted-foreground">No runs match this filter.</p>
                  <Button variant="outline" size="sm" onClick={clearFilters}>
                    Clear filters
                  </Button>
                </div>
              ) : undefined
            }
            empty={
              <div className="flex flex-col items-center gap-4 text-center">
                <div>
                  <p className="font-medium">No runs yet</p>
                  <p className="text-sm text-muted-foreground">
                    Launch a Snakemake workflow to solve networks on a backend.
                  </p>
                </div>
                {newRunButton(readOnly)}
              </div>
            }
          />

          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              {total} run{total === 1 ? "" : "s"}
            </span>
            <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setList({ offset: o })} />
          </div>
        </div>
      </div>
    </div>
  )
}
