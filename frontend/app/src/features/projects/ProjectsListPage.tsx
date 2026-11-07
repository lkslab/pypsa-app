import {
  FolderOpen,
  FolderPlus,
  Loader2,
  MoreHorizontal,
  Pencil,
  Trash2,
  Users,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ListColumn } from "@/components/list-controls"
import { ListPage, ListShell } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import type { ProjectResponse } from "@/lib/api/types"
import { projectsQuery } from "@/lib/api/queries"
import { useNavigate } from "react-router"
import { canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/stores/auth"
import { QueryBoundary } from "@/components/QueryBoundary"
import { showDialog } from "@/stores/dialogs"
import { createdColumn } from "./columns"
import { ProjectNameCell } from "./ProjectNameCell"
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
  createdColumn(),
]

/** The New project button, see `useNewProject`. */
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

const projectRowMenu = (p: ProjectResponse) => (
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
)

/** The projects manager. A project is the container everything else lives in. */
export default function ProjectsListPage() {
  const { deploymentMode } = useAuth()
  // Local mode shares with no one and every project reads as owned there, so
  // nothing on this page speaks of roles.
  const isLocal = deploymentMode === "local"

  const navigate = useNavigate()
  const columns = isLocal ? COLUMNS.filter((c) => c.value !== "role") : COLUMNS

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
        <ListPage
          storageKey="projects"
          query={projectsQuery}
          columns={columns}
          sort={{ by: "created_at" }}
          noun="project"
          searchPlaceholder="Search projects…"
          primary={{
            header: "Name",
            sortField: "name",
            cell: (p) => <ProjectNameCell project={p} showVisibility={!isLocal} />,
          }}
          rowKey={(p) => p.id}
          onRowClick={(p) => navigate(`/projects/${p.id}`)}
          rowMenu={projectRowMenu}
          empty={{
            title: "No projects yet",
            description:
              "A project keeps the networks, runs, reports and chats of one piece of work together.",
            action: <NewProjectLauncher variant="outline" />,
          }}
          filteredEmpty="No projects match this filter."
        />
      </QueryBoundary>
    </ListShell>
  )
}
