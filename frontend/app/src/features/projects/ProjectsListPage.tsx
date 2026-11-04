import { FolderOpen, FolderPlus, Globe, Loader2, MoreHorizontal, Pencil, Trash2, Users } from "lucide-react"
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
import { ColumnsMenu, ListTable, type ListColumn } from "@/components/list-controls"
import { ListBody, ListShell, PAGE_SIZE } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import type { ProjectResponse } from "@/lib/api/types"
import { useProjects } from "@/lib/api/queries"
import { DateTime } from "@/components/date-time"
import { useNavigate } from "react-router"
import { canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { QueryBoundary } from "@/components/QueryBoundary"
import { showDialog } from "@/stores/dialogs"
import { useListState, useOffsetGuard } from "@/components/use-list-state"
import { useNewProject } from "./new-project"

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
    cellClassName: "min-w-0 truncate text-sm text-muted-foreground",
    cell: (p) => <DateTime value={p.created_at} />,
  },
]

/**
 * Names a project and navigates there, leaving no session behind so the
 * workspace opens on the launch page. The workspace stays empty, the
 * assistant clones a workflow into it on request.
 */
function NewProjectLauncher({
  className,
  variant = "default",
}: {
  className?: string
} & Pick<React.ComponentProps<typeof Button>, "variant">) {
  const { start, starting } = useNewProject()

  return (
    <Button disabled={starting} onClick={start} className={className} variant={variant}>
      {starting ? <Loader2 className="size-4 animate-spin" /> : <FolderPlus className="size-4" />}
      New project
    </Button>
  )
}

type ListState = ReturnType<typeof useListState<"projects", ListColumn<ProjectResponse>>>

/** The list read and table, inside the page boundary so the header survives a failed read. */
function ProjectsBody({
  isLocal,
  columns,
  state,
}: {
  isLocal: boolean
  columns: ListColumn<ProjectResponse>[]
  state: ListState
}) {
  const navigate = useNavigate()
  const { list, setList, params, visibleColumns, toggleSort, filtered, clearFilters } = state
  const { offset, sortBy, sortDir } = list
  const { data, isLoading, isFetching } = useProjects(params)

  const total = data?.meta.total ?? 0
  useOffsetGuard(offset, total, isLoading, setList)

  return (
    <ListBody
        list={list}
        setList={setList}
        filtered={filtered}
        clearFilters={clearFilters}
        total={total}
        noun="project"
        searchPlaceholder="Search projects…"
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
                {/* Registered directories can be moved or removed outside the app. */}
                {p.path_missing && <Badge variant="destructive">directory missing</Badge>}
              </div>
            )}
            rowMenu={(p) => (
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<IconButton label="Project actions" size="icon" className="size-7" />}
                >
                  <MoreHorizontal className="size-4" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    onClick={() => showDialog({ kind: "edit-project", projectId: p.id, tab: "members" })}
                  >
                    <Users className="size-4" />
                    Members
                  </DropdownMenuItem>
                  {canOwn(p.effective_role) && (
                    <>
                      <DropdownMenuItem
                        onClick={() => showDialog({ kind: "edit-project", projectId: p.id, tab: "general" })}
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
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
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
                  <NewProjectLauncher variant="outline" />
                </EmptyContent>
              </Empty>
            }
          />
      </ListBody>
  )
}

/** The projects manager. A project is the container everything else lives in. */
export default function ProjectsListPage() {
  const { deploymentMode } = useAuth()
  // Local mode shares with no one and every project reads as owned there, so
  // nothing on this page speaks of roles.
  const isLocal = deploymentMode === "local"

  const columns = isLocal ? COLUMNS.filter((c) => c.value !== "role") : COLUMNS
  const state = useListState<"projects", ListColumn<ProjectResponse>>("projects", columns, {
    sortBy: "created_at",
    pageSize: PAGE_SIZE,
    facets: [],
  })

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
          <NewProjectLauncher />
        </>
      }
    >
      <QueryBoundary>
        <ProjectsBody isLocal={isLocal} columns={columns} state={state} />
      </QueryBoundary>
    </ListShell>
  )
}
