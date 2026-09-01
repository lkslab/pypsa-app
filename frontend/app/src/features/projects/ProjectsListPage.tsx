import { useState } from "react"
import {
  Eye,
  FolderOpen,
  FolderPlus,
  Globe,
  Loader2,
  Lock,
  MoreHorizontal,
  Pencil,
  Sparkles,
  Trash2,
  User,
  X,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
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
import { TableSkeleton } from "@/components/skeletons"
import type { ProjectResponse } from "@/lib/api/client"
import { createAgentSession, showApiError, useCreateProject, useProjects } from "@/lib/api/queries"
import { DateTime } from "@/components/date-time"
import { useNavigate } from "react-router"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

const PAGE_SIZE = 25

const VISIBILITY_OPTIONS = [
  { value: "public", label: "Public" },
  { value: "private", label: "Private" },
]

// The project list carries no usernames, so the owner facet offers the one value
// the backend resolves without them.
const OWNER_OPTIONS = [{ value: "me", label: "Mine" }]

const COLUMNS: ListColumn<ProjectResponse>[] = [
  {
    value: "description",
    label: "Description",
    className: "hidden md:table-cell",
    cellClassName: "max-w-xs truncate text-xs text-muted-foreground",
    cell: (p) => p.description || "–",
  },
  {
    value: "visibility",
    label: "Visibility",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm",
    cell: (p) => (p.visibility === "public" ? "Public" : "Private"),
  },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (p) => <DateTime value={p.created_at} />,
  },
]

/**
 * The shortest way into a chat. A session can only be filed under a project that
 * already exists, so this makes both and records the session, which is what the
 * workspace chat pane opens on. The provisional name is changed in the project
 * settings dialog later.
 */
function NewChatLauncher() {
  const navigate = useNavigate()
  const createProject = useCreateProject()
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const [starting, setStarting] = useState(false)

  const start = async () => {
    setStarting(true)
    let project
    try {
      project = await createProject.mutateAsync({ name: "Untitled project", visibility: "private" })
    } catch {
      // The mutation has already reported it.
      setStarting(false)
      return
    }
    // The project stands whether or not the session lands, so the reader goes to
    // it either way and the chat pane offers to start one.
    try {
      const session = await createAgentSession(project.id)
      setActiveSession(project.id, session.id)
    } catch (error) {
      showApiError(error)
    }
    navigate(`/projects/${project.id}`)
  }

  return (
    <Button disabled={starting} onClick={() => void start()}>
      {starting ? <Loader2 className="size-4 animate-spin" /> : <Sparkles className="size-4" />}
      New chat
    </Button>
  )
}

/** The projects manager. A project is the container everything else lives in. */
export default function ProjectsListPage() {
  const { isAdmin, user, agentEnabled, deploymentMode } = useAuth()
  // Local mode shares with no one, so nothing on this page speaks of visibility.
  const isLocal = deploymentMode === "local"
  const navigate = useNavigate()

  const columns = isLocal ? COLUMNS.filter((c) => c.value !== "visibility") : COLUMNS
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "projects",
    columns,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner", "visibility"] },
  )
  const { search, offset, sortBy, sortDir, owner, visibility } = list
  const { data, isLoading, isFetching, error, refetch } = useProjects(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  const mayWrite = (p: ProjectResponse) => isAdmin || !user || user.id === p.user_id

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-10">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-semibold tracking-tight">Projects</h1>
            <p className="text-sm text-muted-foreground">
              {isLocal
                ? "Group networks, runs, reports and chats."
                : "Group networks, runs, reports and chats, and share them as one."}
            </p>
          </div>
          {/* Only local mode has a filesystem of the user's to adopt from. */}
          {deploymentMode === "local" && (
            <Button variant="outline" onClick={() => showDialog({ kind: "open-folder" })}>
              <FolderOpen className="size-4" />
              Open folder
            </Button>
          )}
          <Button variant="outline" onClick={() => showDialog({ kind: "new-project" })}>
            <FolderPlus className="size-4" />
            New project
          </Button>
          {agentEnabled && <NewChatLauncher />}
        </div>

        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <SearchInput
                className="w-56"
                inputClassName="h-8"
                placeholder="Search projects…"
                value={search}
                onChange={(v) => setList({ search: v, offset: 0 })}
              />
              <FacetFilter
                title="Owner"
                icon={User}
                options={OWNER_OPTIONS}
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
              {filtered && (
                <Button variant="ghost" size="sm" onClick={clearFilters}>
                  <X />
                  Reset
                </Button>
              )}
              <ColumnsMenu
                columns={columns}
                hidden={list.hiddenCols}
                onChange={(v) => setList({ hiddenCols: v })}
              />
            </div>
          </div>

          {isLoading ? (
            <TableSkeleton columns={visibleColumns.length + 2} />
          ) : (
          <ListTable
            columns={visibleColumns}
            rows={data?.data}
            isLoading={isLoading}
            error={error}
            errorLabel="projects"
            onRetry={refetch}
            primaryHeader="Name"
            primarySortField="name"
            sortBy={sortBy}
            sortDir={sortDir}
            onSort={toggleSort}
            rowKey={(p) => p.id}
            onRowClick={(p) => navigate(`/projects/${p.id}`)}
            renderPrimaryCell={(p) => (
              <div className="flex items-center gap-2">
                {!isLocal &&
                  (p.visibility === "public" ? (
                    <Globe className="size-3.5 shrink-0 text-muted-foreground" />
                  ) : (
                    <Lock className="size-3.5 shrink-0 text-muted-foreground" />
                  ))}
                <div className="min-w-0">
                  <div className="truncate font-medium">{p.name}</div>
                  {/* Shows the path, the only thing telling apart two checkouts of the same workflow. */}
                  {p.path && (
                    <div className="truncate font-mono text-xs text-muted-foreground">{p.path}</div>
                  )}
                </div>
                {/* Registered directories can be moved or removed outside the app. */}
                {p.path_missing && <Badge variant="destructive">directory missing</Badge>}
              </div>
            )}
            rowMenu={(p) =>
              mayWrite(p) && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <Button variant="ghost" size="icon" className="size-7" aria-label="Project actions" />
                    }
                  >
                    <MoreHorizontal className="size-4" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem
                      onClick={() => showDialog({ kind: "edit-project", projectId: p.id })}
                    >
                      <Pencil className="size-4" />
                      Settings
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      variant="destructive"
                      onClick={() => showDialog({ kind: "delete-project", projectId: p.id })}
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
                    <EmptyTitle>No projects match this filter.</EmptyTitle>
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
                  <EmptyTitle>No projects yet</EmptyTitle>
                  <EmptyDescription>
                    A project keeps the networks, runs, reports and chats of one piece of work together.
                  </EmptyDescription>
                </EmptyHeader>
                <EmptyContent>
                  <Button onClick={() => showDialog({ kind: "new-project" })}>
                    <FolderPlus className="size-4" />
                    New project
                  </Button>
                </EmptyContent>
              </Empty>
            }
          />
          )}

          <div className="flex items-center justify-between text-sm text-muted-foreground">
            <span>
              {total} project{total === 1 ? "" : "s"}
            </span>
            <Pager offset={offset} pageSize={PAGE_SIZE} total={total} onOffset={(o) => setList({ offset: o })} />
          </div>
        </div>
      </div>
    </div>
  )
}
