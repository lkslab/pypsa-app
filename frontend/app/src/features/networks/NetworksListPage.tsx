import { useRef, useState, type DragEvent } from "react"
import {
  Download,
  Eye,
  Folder,
  Globe,
  Loader2,
  Lock,
  MoreHorizontal,
  Pencil,
  Play,
  Plus,
  Trash2,
  User,
  X,
} from "lucide-react"
import { toast } from "sonner"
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
import type { NetworkResponse } from "@/lib/api/client"
import { useActiveRunCount, useNetworks, useUpdateNetwork } from "@/lib/api/queries"
import { formatBytes } from "@/lib/format"
import { DateTime } from "@/components/date-time"
import { componentCounts } from "@/lib/registry/components"
import { useNavigate } from "react-router"
import { useOpenStandalone } from "@/features/workspace/open"
import {
  AssignProjectItems,
  ProjectCell,
  useProjectFacetOptions,
  useProjectLookup,
  reachLabel,
} from "@/features/projects/AssignProjectMenu"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { showDialog } from "@/stores/dialogs"

const PAGE_SIZE = 25

const ACCEPTED_UPLOAD_EXTENSIONS = /\.(nc|h5|xlsx)$/i

const VISIBILITY_OPTIONS = [
  { value: "public", label: "Public" },
  { value: "private", label: "Private" },
]

const COLUMNS: ListColumn<NetworkResponse>[] = [
  {
    value: "components",
    label: "Components",
    hint: "Component tables the network holds",
    className: "hidden lg:table-cell",
    cellClassName: "text-xs text-muted-foreground",
    cell: (n) => {
      const summary = componentSummary(n)
      return (
        <span className="block max-w-44 truncate" title={summary}>
          {summary}
        </span>
      )
    },
  },
  {
    value: "snapshots",
    label: "Snapshots",
    hint: "Time steps in the network",
    className: "hidden md:table-cell",
    cell: (n) => n.dimensions?.timesteps.count ?? "–",
  },
  {
    value: "size",
    label: "Size",
    className: "hidden md:table-cell",
    sortField: "record_size",
    cell: (n) => formatBytes(n.record_size),
  },
  {
    value: "project",
    label: "Project",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (n) => <ProjectCell projectId={n.project_id} />,
  },
  {
    value: "owner",
    label: "Owner",
    className: "hidden md:table-cell",
    cellClassName: "text-sm",
    cell: (n) => n.owner.username,
  },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    className: "hidden md:table-cell",
    cellClassName: "text-sm text-muted-foreground",
    cell: (n) => <DateTime value={n.created_at} />,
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
  const { runsEnabled, deploymentMode } = useAuth()
  // Local mode links files in place and shares with no one, so upload, drop
  // and every visibility control disappear from this page there.
  const isLocal = deploymentMode === "local"
  // Local mode links a .nc file in place through the same Open from disk dialog a project checkout uses.
  const openAddNetwork = () => showDialog({ kind: isLocal ? "open-local" : "uploadNetwork" })
  const navigate = useNavigate()
  const openNetwork = useOpenStandalone()
  const activeRuns = useActiveRunCount({ enabled: runsEnabled }).active
  const mayWrite = useMayWrite()
  // Filing under a project is the owner's alone, admin or not.
  const isOwner = useIsOwner()

  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "list",
    COLUMNS,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner", "visibility", "project"] },
  )
  const { search, offset, sortBy, sortDir, owner, visibility, project } = list
  const projectOptions = useProjectFacetOptions()
  const projects = useProjectLookup()
  const { data, isLoading, isFetching, error, refetch } = useNetworks(params)
  const updateNetwork = useUpdateNetwork()

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  const ownerOptions = (data?.meta.owners ?? []).map((u) => ({ value: u.username, label: u.username }))

  const projectOf = (n: NetworkResponse) => (n.project_id ? projects.get(n.project_id) : undefined)

  const [dragging, setDragging] = useState(false)
  // Enter and leave fire per child, so a depth count keeps the overlay steady.
  const dragDepth = useRef(0)

  const onDragEnter = (e: DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return
    e.preventDefault()
    dragDepth.current += 1
    setDragging(true)
  }
  const onDragLeave = () => {
    dragDepth.current -= 1
    if (dragDepth.current <= 0) setDragging(false)
  }
  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    dragDepth.current = 0
    setDragging(false)
    const file = e.dataTransfer.files[0]
    if (!file) return
    if (!ACCEPTED_UPLOAD_EXTENSIONS.test(file.name)) {
      toast.error("Only .nc, .h5 or .xlsx network files can be uploaded")
      return
    }
    showDialog({ kind: "uploadNetwork", file })
  }

  // A dropped browser file carries no path, so local mode has nothing to link and takes no drops.
  const dropHandlers = isLocal
    ? {}
    : { onDragEnter, onDragLeave, onDragOver: (e: DragEvent) => e.preventDefault(), onDrop }

  return (
    <div className="relative h-full overflow-y-auto" {...dropHandlers}>
      {dragging && (
        <div className="pointer-events-none absolute inset-0 z-50 flex items-center justify-center bg-background/80 backdrop-blur-sm">
          <div className="rounded-lg border-2 border-dashed border-primary px-8 py-6 text-sm font-medium">
            Drop a .nc, .h5 or .xlsx file to upload
          </div>
        </div>
      )}
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          {/* basis-64 makes the two action buttons wrap below the text on narrow screens. */}
          <div className="min-w-0 flex-1 basis-64">
            <h1 className="text-2xl font-semibold tracking-tight">Networks</h1>
            <p className="text-sm text-muted-foreground">Browse, inspect and solve energy system networks.</p>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" onClick={openAddNetwork}>
              <Plus className="size-4" />
              Import network
            </Button>
            {runsEnabled && (
              <Button onClick={() => showDialog({ kind: "newRun" })}>
                <Play className="size-4" />
                Launch run
              </Button>
            )}
          </div>
        </div>

        {activeRuns > 0 && (
          <button
            onClick={() => navigate("/runs")}
            className="-my-4 flex items-center gap-2 self-start text-sm text-muted-foreground hover:text-foreground"
          >
            <span aria-hidden className="size-2 shrink-0 animate-pulse rounded-full bg-info" />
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
              {!isLocal && (
                <FacetFilter
                  title="Visibility"
                  icon={Eye}
                  options={VISIBILITY_OPTIONS}
                  selected={visibility}
                  onChange={(v) => setList({ visibility: v, offset: 0 })}
                />
              )}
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
            errorLabel="networks"
            onRetry={refetch}
            primaryHeader="Name"
            primarySortField="name"
            sortBy={sortBy}
            sortDir={sortDir}
            onSort={toggleSort}
            rowKey={(n) => n.id}
            // The list spans every project, so a network opens on its own page.
            onRowClick={(n) => openNetwork({ kind: "network", networkId: n.id })}
            renderPrimaryCell={(n) => (
              <div className="flex items-center gap-2">
                {/* A project decides the reach of what it holds, so the server's
                    effective visibility is what the badge states. */}
                {!isLocal && (
                  <span className="shrink-0" title={reachLabel(n.effective_visibility, projectOf(n)?.name)}>
                    {n.effective_visibility === "public" ? (
                      <Globe className="size-3.5 text-muted-foreground" />
                    ) : (
                      <Lock className="size-3.5 text-muted-foreground" />
                    )}
                  </span>
                )}
                <div className="min-w-0">
                  <div className="truncate font-medium">{n.name || n.filename}</div>
                  {n.name && <div className="truncate text-xs text-muted-foreground">{n.filename}</div>}
                </div>
                {n.record_missing && <Badge variant="destructive">file missing</Badge>}
              </div>
            )}
            rowMenu={(n) =>
              mayWrite(n.owner.username) && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={<IconButton label="Network actions" size="icon" className="size-7" />}
                  >
                    <MoreHorizontal className="size-4" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem render={<a href={`/api/v1/networks/${n.id}/export`} download />}>
                      <Download className="size-4" />
                      Download .nc
                    </DropdownMenuItem>
                    <DropdownMenuItem onClick={() => showDialog({ kind: "renameNetwork", network: n })}>
                      <Pencil className="size-4" />
                      Rename
                    </DropdownMenuItem>
                    {isOwner(n.owner.username) && (
                      <>
                        <AssignProjectItems
                          kind="network"
                          objectId={n.id}
                          projectId={n.project_id}
                          effectiveVisibility={n.effective_visibility}
                        />
                        <DropdownMenuSeparator />
                      </>
                    )}
                    {/* While attached the project owns the reach, so there is nothing to set here. */}
                    {!isLocal && !projectOf(n) && (
                      <DropdownMenuItem
                        onClick={() =>
                          // Taking access away needs no confirm, handing it out does.
                          n.visibility === "public"
                            ? updateNetwork.mutate({ id: n.id, visibility: "private" })
                            : showDialog({
                                kind: "publishNetwork",
                                id: n.id,
                                label: n.name || n.filename,
                              })
                        }
                      >
                        {n.visibility === "public" ? (
                          <Lock className="size-4" />
                        ) : (
                          <Globe className="size-4" />
                        )}
                        Make {n.visibility === "public" ? "private" : "public"}
                      </DropdownMenuItem>
                    )}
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
                <Empty className="border-0 py-0">
                  <EmptyHeader>
                    <EmptyTitle>No networks match this filter.</EmptyTitle>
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
                  <EmptyTitle>No networks yet</EmptyTitle>
                  <EmptyDescription>
                    Import a network file (<code>.nc</code>, <code>.h5</code>, <code>.xlsx</code>) to browse it in
                    tables and charts.
                  </EmptyDescription>
                </EmptyHeader>
                <EmptyContent>
                  <Button variant="outline" onClick={openAddNetwork}>
                    <Plus className="size-4" />
                    Import network
                  </Button>
                </EmptyContent>
              </Empty>
            }
          />

          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              {total} network{total === 1 ? "" : "s"}
            </span>
            <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setList({ offset: o })} />
          </div>
        </div>
      </div>
    </div>
  )
}
