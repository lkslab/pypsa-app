import { useState } from "react"
import { FolderOpen, FolderPlus, Globe, Loader2, MoreHorizontal, Pencil, Trash2, User } from "lucide-react"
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
import { ColumnsMenu, FacetFilter, ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody, ListShell, PAGE_SIZE } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import type { ProjectResponse } from "@/lib/api/client"
import {
  createAgentSession,
  showApiError,
  useCreateProject,
  useProjects,
} from "@/lib/api/queries"
import { DateTime } from "@/components/date-time"
import { useNavigate } from "react-router"
import { canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/stores/use-list-state"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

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
    value: "role",
    label: "Role",
    hint: "Your role on this project",
    className: "hidden lg:table-cell",
    cellClassName: "text-sm",
    cell: (p) => <Badge variant="secondary">{ROLE_LABEL[p.effective_role]}</Badge>,
  },
  {
    value: "created",
    label: "Created",
    sortField: "created_at",
    cellClassName: "text-sm text-muted-foreground",
    cell: (p) => <DateTime value={p.created_at} />,
  },
]

/** Lowest N such that `Untitled project N` is not already in the list, starting at 1. */
function untitledName(projects: ProjectResponse[]): string {
  const taken = new Set(
    projects
      .map((p) => /^Untitled project (\d+)$/.exec(p.name)?.[1])
      .filter((n): n is string => n !== undefined)
      .map(Number),
  )
  let n = 1
  while (taken.has(n)) n++
  return `Untitled project ${n}`
}

/**
 * Names a project, opens a chat inside it, then navigates there. The workspace
 * stays empty, the assistant clones a workflow into it on request. Only the
 * create step blocks the click.
 */
function NewProjectLauncher({
  projects,
  className,
  variant = "default",
}: {
  projects: ProjectResponse[]
  className?: string
} & Pick<React.ComponentProps<typeof Button>, "variant">) {
  const navigate = useNavigate()
  const createProject = useCreateProject()
  const setActiveSession = useWorkspaceLayout((s) => s.setActiveSession)
  const [starting, setStarting] = useState(false)

  const start = async () => {
    setStarting(true)
    let project
    try {
      project = await createProject.mutateAsync({ name: untitledName(projects) })
    } catch {
      // The mutation has already reported it.
      setStarting(false)
      return
    }
    try {
      const session = await createAgentSession(project.id)
      setActiveSession(project.id, session.id)
    } catch (error) {
      showApiError(error)
    }
    navigate(`/projects/${project.id}`)
  }

  return (
    <Button disabled={starting} onClick={() => void start()} className={className} variant={variant}>
      {starting ? <Loader2 className="size-4 animate-spin" /> : <FolderPlus className="size-4" />}
      New project
    </Button>
  )
}

/** The projects manager. A project is the container everything else lives in. */
export default function ProjectsListPage() {
  const { deploymentMode } = useAuth()
  // Local mode shares with no one and every project reads as owned there, so
  // nothing on this page speaks of roles.
  const isLocal = deploymentMode === "local"
  const navigate = useNavigate()

  const columns = isLocal ? COLUMNS.filter((c) => c.value !== "role") : COLUMNS
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = useListState(
    "projects",
    columns,
    { sortBy: "created_at", pageSize: PAGE_SIZE, facets: ["owner"] },
  )
  const { offset, sortBy, sortDir, owner } = list
  const { data, isLoading, isFetching, error, refetch } = useProjects(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  return (
    <ListShell
      title="Projects"
      description={
        isLocal
          ? "Group networks, runs, reports and chats."
          : "Group networks, runs, reports and chats, and share them as one."
      }
      actions={
        <>
          {/* Only local mode has a filesystem of the user's to adopt from. */}
          {isLocal && (
            <Button variant="outline" onClick={() => showDialog({ kind: "open-local" })}>
              <FolderOpen className="size-4" />
              Import project
            </Button>
          )}
          <NewProjectLauncher projects={data?.data ?? []} />
        </>
      }
    >
      <ListBody
        list={list}
        setList={setList}
        filtered={filtered}
        clearFilters={clearFilters}
        total={total}
        noun="project"
        searchPlaceholder="Search projects…"
        facets={
          <>
            <FacetFilter
              title="Owner"
              icon={User}
              options={OWNER_OPTIONS}
              selected={owner}
              onChange={(v) => setList({ owner: v, offset: 0 })}
            />
          </>
        }
        trailing={
          <>
            {isFetching && <Loader2 className="size-3.5 animate-spin text-muted-foreground" />}
            <ColumnsMenu
              columns={columns}
              hidden={list.hiddenCols}
              onChange={(v) => setList({ hiddenCols: v })}
            />
          </>
        }
      >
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
              {!isLocal && p.instance_visible && (
                <Globe
                  className="size-3.5 shrink-0 text-muted-foreground"
                  aria-label="Visible to everyone on this instance"
                />
              )}
              <div className="min-w-0">
                <div className="truncate font-medium">{p.name}</div>
                {/* Shows the path, the only thing telling apart two checkouts of the same workflow. */}
                {p.path && (
                  <div className="truncate font-mono text-xs text-muted-foreground">{p.path}</div>
                )}
              </div>
              {p.is_personal && <Badge variant="outline">Personal</Badge>}
              {/* Registered directories can be moved or removed outside the app. */}
              {p.path_missing && <Badge variant="destructive">directory missing</Badge>}
            </div>
          )}
          rowMenu={(p) =>
            canOwn(p.effective_role) && (
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<IconButton label="Project actions" size="icon" className="size-7" />}
                >
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onClick={() => showDialog({ kind: "edit-project", projectId: p.id })}>
                    <Pencil className="size-4" />
                    Settings
                  </DropdownMenuItem>
                  {/* A personal project is the account's own and cannot be deleted. */}
                  {!p.is_personal && (
                    <DropdownMenuItem
                      variant="destructive"
                      onClick={() => showDialog({ kind: "delete-project", projectId: p.id })}
                    >
                      <Trash2 className="size-4" />
                      Delete
                    </DropdownMenuItem>
                  )}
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
                <NewProjectLauncher projects={data?.data ?? []} variant="outline" />
              </EmptyContent>
            </Empty>
          }
        />
      </ListBody>
    </ListShell>
  )
}
