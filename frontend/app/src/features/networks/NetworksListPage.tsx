import { Eye, Globe, Loader2, Lock, MoreHorizontal, Pencil, Play, Trash2, Upload, User, X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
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
import { useAuth, useMayWrite } from "@/stores/auth"
import { type NetworkResponse } from "@/lib/api/client"
import { useActiveRunCount, useNetworks, useUpdateNetwork } from "@/lib/api/queries"
import { formatBytes, formatRelative } from "@/lib/format"
import { componentCounts } from "@/lib/registry/components"
import { useNavigate } from "react-router"
import { useOpenInWorkspace } from "@/features/workspace/open"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"

const PAGE_SIZE = 25

const VISIBILITY_OPTIONS = [
  { value: "public", label: "Public" },
  { value: "private", label: "Private" },
]

const COLUMNS: ListColumn<NetworkResponse>[] = [
  {
    value: "components",
    label: "Components",
    className: "hidden lg:table-cell",
    cellClassName: "text-xs text-muted-foreground",
    cell: (n) => componentSummary(n),
  },
  {
    value: "snapshots",
    label: "Snapshots",
    className: "hidden md:table-cell",
    cell: (n) => n.dimensions?.timesteps.count ?? "–",
  },
  {
    value: "size",
    label: "Size",
    className: "hidden md:table-cell",
    sortField: "file_size",
    cell: (n) => formatBytes(n.file_size),
  },
  { value: "owner", label: "Owner", cellClassName: "text-sm", cell: (n) => n.owner.username },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (n) => formatRelative(n.created_at),
  },
]

function componentSummary(network: NetworkResponse): string {
  const counts = componentCounts(network.components_count)
  if (!counts) return "–"
  return (
    Object.entries(counts)
      .filter(([, n]) => n > 0)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 4)
      .map(([name, n]) => `${n} ${name}`)
      .join(" · ") || "empty"
  )
}

/** The networks manager. The full list, with everything you can do to a network. */
export default function NetworksListPage() {
  const { readOnly, runsEnabled } = useAuth()
  const navigate = useNavigate()
  const openInWorkspace = useOpenInWorkspace()
  const activeRuns = useActiveRunCount({ enabled: runsEnabled }).active
  const mayWrite = useMayWrite()

  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "list",
    COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner", "visibility"] },
  )
  const { search, offset, sortBy, sortDir, owner, visibility } = list
  const { data, isLoading, isFetching, error, refetch } = useNetworks(params)
  const updateNetwork = useUpdateNetwork()

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  const ownerOptions = (data?.meta.owners ?? []).map((u) => ({ value: u.username, label: u.username }))

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">Networks</h1>
            <p className="text-sm text-muted-foreground">Browse, inspect and solve energy system networks.</p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              disabled={readOnly}
              onClick={() => showDialog({ kind: "uploadNetwork" })}
            >
              <Upload className="size-4" />
              Upload network
            </Button>
            {runsEnabled && (
              <Button onClick={() => showDialog({ kind: "newRun" })} disabled={readOnly}>
                <Play className="size-4" />
                New run
              </Button>
            )}
          </div>
        </div>

        {activeRuns > 0 && (
          <button
            onClick={() => navigate("/runs")}
            className="-my-4 flex items-center gap-2 self-start text-sm text-muted-foreground hover:text-foreground"
          >
            <span className="size-2 shrink-0 animate-pulse rounded-full bg-cyan-600" />
            {activeRuns} run{activeRuns === 1 ? "" : "s"} active
            <span className="underline underline-offset-2">view</span>
          </button>
        )}

        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <SearchInput
                className="w-56"
                inputClassName="h-8"
                placeholder="Search networks…"
                value={search}
                onChange={(v) => setList({ search: v, offset: 0 })}
              />
              <FacetFilter
                title="Owner"
                icon={User}
                options={ownerOptions}
                selected={owner}
                onChange={(v) => setList({ owner: v, offset: 0 })}
              />
              <FacetFilter
                title="Visibility"
                icon={Eye}
                options={VISIBILITY_OPTIONS}
                selected={visibility}
                onChange={(v) => setList({ visibility: v, offset: 0 })}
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
            errorLabel="networks"
            onRetry={refetch}
            primaryHeader="Name"
            primarySortField="name"
            sortBy={sortBy}
            sortDir={sortDir}
            onSort={toggleSort}
            rowKey={(n) => n.id}
            // A network opens in the workspace, the one tabbed surface of the app.
            onRowClick={(n) => openInWorkspace({ kind: "network", networkId: n.id })}
            renderPrimaryCell={(n) => (
              <div className="flex items-center gap-2">
                {n.visibility === "public" ? (
                  <Globe className="size-3.5 shrink-0 text-muted-foreground" />
                ) : (
                  <Lock className="size-3.5 shrink-0 text-muted-foreground" />
                )}
                <div className="min-w-0">
                  <div className="truncate font-medium">{n.name || n.filename}</div>
                  {n.name && <div className="truncate text-xs text-muted-foreground">{n.filename}</div>}
                </div>
                {n.file_missing && <Badge variant="destructive">file missing</Badge>}
              </div>
            )}
            rowMenu={(n) =>
              mayWrite(n.owner.username) && (
                <DropdownMenu>
                  <DropdownMenuTrigger render={<Button variant="ghost" size="icon" className="size-7" />}>
                    <MoreHorizontal className="size-4" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem onClick={() => showDialog({ kind: "renameNetwork", network: n })}>
                      <Pencil className="size-4" />
                      Rename
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      onClick={() =>
                        // Taking access away needs no confirm; handing it out does.
                        n.visibility === "public"
                          ? updateNetwork.mutate({ id: n.id, visibility: "private" })
                          : showDialog({
                              kind: "publishNetwork",
                              id: n.id,
                              label: n.name || n.filename,
                            })
                      }
                    >
                      {n.visibility === "public" ? <Lock className="size-4" /> : <Globe className="size-4" />}
                      Make {n.visibility === "public" ? "private" : "public"}
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      variant="destructive"
                      onClick={() =>
                        showDialog({ kind: "deleteNetwork", id: n.id, label: n.name || n.filename })
                      }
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
                  <p className="text-muted-foreground">No networks match this filter.</p>
                  <Button variant="outline" size="sm" onClick={clearFilters}>
                    Clear filters
                  </Button>
                </div>
              ) : undefined
            }
            empty={
              <div className="flex flex-col items-center gap-4 text-center">
                <div>
                  <p className="font-medium">No networks yet</p>
                  <p className="text-sm text-muted-foreground">
                    Import a PyPSA <code>.nc</code> file to explore it on the map, in tables and in charts.
                  </p>
                </div>
                <Button onClick={() => showDialog({ kind: "uploadNetwork" })} disabled={readOnly}>
                  <Upload className="size-4" />
                  Upload network
                </Button>
              </div>
            }
          />

          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              {total} network{total === 1 ? "" : "s"}
              {readOnly && " · demo mode: read-only"}
            </span>
            <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setList({ offset: o })} />
          </div>
        </div>
      </div>
    </div>
  )
}
