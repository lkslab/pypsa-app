import { Activity, Ban, Folder, Loader2, MoreHorizontal, Play, RotateCcw, Server, Trash2, X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from "@/components/ui/empty"
import {
  ColumnsMenu,
  FacetFilter,
  ListTable,
  Pager,
  SearchInput,
  type ListColumn,
} from "@/components/list-controls"
import { IconButton } from "@/components/icon-button"
import { useAuth, useIsOwner, useMayWrite } from "@/stores/auth"
import type { RunStatus, RunSummary } from "@/lib/api/client"
import { isTerminalRun, useRuns } from "@/lib/api/queries"
import { DateTime } from "@/components/date-time"
import { useNavigate } from "react-router"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"
import { RunProgress, RunStatusBadge, RUN_STATUS_LABEL } from "./status"
import { useRerun } from "./use-rerun"
import {
  AssignProjectItems,
  ProjectCell,
  useProjectFacetOptions,
} from "@/features/projects/AssignProjectMenu"

const PAGE_SIZE = 25

const COLUMNS: ListColumn<RunSummary>[] = [
  { value: "status", label: "Status", cell: (r) => <RunStatusBadge status={r.status} /> },
  {
    value: "progress",
    label: "Progress",
    hint: "Finished rules over total rules",
    className: "hidden md:table-cell",
    cell: (r) => <RunProgress finished={r.jobs_finished} total={r.total_job_count} />,
  },
  {
    value: "backend",
    label: "Backend",
    hint: "Where the run executes",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm",
    cell: (r) => r.backend.name,
  },
  {
    value: "project",
    label: "Project",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => <ProjectCell projectId={r.project_id} />,
  },
  {
    value: "owner",
    label: "Owner",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (r) => r.owner.username,
  },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (r) => <DateTime value={r.created_at} />,
  },
]

const openNewRun = () => showDialog({ kind: "newRun" })

const newRunButtonContent = (
  <>
    <Play className="size-4" />
    Launch run
  </>
)

/** The runs manager. Every run, with everything you can do to one. */
export default function RunsListPage() {
  const { runsEnabled, mode, deploymentMode } = useAuth()
  const navigate = useNavigate()
  const mayWrite = useMayWrite()
  // Filing under a project is the owner's alone, admin or not.
  const isOwner = useIsOwner()
  const { rerun } = useRerun()

  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "list",
    COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["status", "backend", "project"] },
  )
  const { search, offset, sortBy, sortDir, status, backend, project } = list
  const projectOptions = useProjectFacetOptions()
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
  if (!runsEnabled)
    return deploymentMode === "local" ? (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Runs not installed</EmptyTitle>
          <EmptyDescription>
            Install the runs extra to launch workflows locally:{" "}
            <code className="rounded-sm bg-muted px-1.5 py-0.5 font-mono text-xs">
              pip install &quot;pypsa-app[runs]&quot;
            </code>
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    ) : (
      <Empty className="h-full border-0">
        <EmptyHeader>
          <EmptyTitle>Runs unavailable</EmptyTitle>
          <EmptyDescription>Runs are not enabled on this server.</EmptyDescription>
        </EmptyHeader>
      </Empty>
    )

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">Runs</h1>
            <p className="text-sm text-muted-foreground">Workflow runs executed on a compute backend.</p>
          </div>
          <Button onClick={openNewRun}>{newRunButtonContent}</Button>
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
              <FacetFilter
                title="Project"
                icon={Folder}
                options={projectOptions}
                selected={project}
                onChange={(v) => setList({ project: v, offset: 0 })}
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
            onRowClick={(r) => navigate(`/runs/${r.id}`)}
            renderPrimaryCell={(r) => (
              <>
                <div className="flex min-w-0 max-w-36 items-center gap-2 md:max-w-72">
                  <div className="min-w-0 truncate font-medium">{r.workflow}</div>
                  {r.kind === "baseline" && (
                    <Badge variant="outline" className="shrink-0">
                      Baseline
                    </Badge>
                  )}
                  {r.kind === "bundle" && (
                    <Badge variant="outline" className="shrink-0">
                      Bundle
                    </Badge>
                  )}
                </div>
                <div className="truncate text-xs text-muted-foreground">
                  {r.git_sha?.slice(0, 8) ?? r.git_ref ?? "default"}
                  {r.git_dirty && (
                    <>
                      {" · "}
                      <span
                        className="text-warning"
                        title="this run executed against a modified tree"
                      >
                        edited
                      </span>
                    </>
                  )}
                </div>
              </>
            )}
            rowMenu={(r) =>
              mayWrite(r.owner.username) && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={<IconButton label="Run actions" size="icon" className="size-7" />}
                  >
                    <MoreHorizontal className="size-4" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {isTerminalRun(r.status) && (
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
                    {isOwner(r.owner.username) && (
                      <>
                        <AssignProjectItems
                          kind="run"
                          objectId={r.id}
                          projectId={r.project_id}
                          effectiveVisibility={r.effective_visibility}
                        />
                        <DropdownMenuSeparator />
                      </>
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
                <Empty className="border-0 py-0">
                  <EmptyHeader>
                    <EmptyTitle>No runs match this filter.</EmptyTitle>
                  </EmptyHeader>
                  <EmptyContent>
                    <Button variant="outline" size="sm" onClick={clearFilters}>
                      Clear filters
                    </Button>
                  </EmptyContent>
                </Empty>
              ) : undefined
            }
            empty={
              <Empty className="border-0 py-0">
                <EmptyHeader>
                  <EmptyTitle>No runs yet</EmptyTitle>
                  <EmptyDescription>
                    Launch a workflow to build and solve networks on a backend.
                  </EmptyDescription>
                </EmptyHeader>
                <EmptyContent>
                  <Button variant="outline" onClick={openNewRun}>
                    {newRunButtonContent}
                  </Button>
                </EmptyContent>
              </Empty>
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
