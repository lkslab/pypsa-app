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
import { FieldLabel } from "@/components/ui/field"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { ListColumn } from "@/components/list-controls"
import { ListPage, ListShell } from "@/components/list-page"
import { IconButton } from "@/components/icon-button"
import type { ProjectResponse } from "@/lib/api/types"
import { projectsQuery, useModels } from "@/lib/api/queries"
import { useState } from "react"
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

/** The registry model a new project binds, preselecting the server's default until the user picks. */
function useModelChoice() {
  const { data } = useModels()
  const [picked, setPicked] = useState<string | undefined>()
  return { models: data?.models ?? [], model: picked ?? data?.default_model, setPicked }
}

/** The model select beside the New project button. Renders nothing until the registry loads. */
function ModelSelect({ choice }: { choice: ReturnType<typeof useModelChoice> }) {
  if (choice.models.length === 0) return null
  return (
    <>
      <FieldLabel htmlFor="project-model" className="text-sm">
        Model
      </FieldLabel>
      <Select
        value={choice.model}
        onValueChange={(v) => v && choice.setPicked(v)}
        // Without items the trigger shows the raw id instead of the display name.
        items={choice.models.map((m) => ({ value: m.id, label: m.display_name }))}
      >
        <SelectTrigger
          id="project-model"
          className="min-w-0 flex-1 md:w-44 md:min-w-32 md:max-w-full md:flex-none"
        >
          <SelectValue className="truncate" />
        </SelectTrigger>
        <SelectContent>
          {choice.models.map((m) => (
            <SelectItem key={m.id} value={m.id}>
              {m.display_name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </>
  )
}

/** The New project button, see `useNewProject`. It binds the model the select holds. */
function NewProjectLauncher({
  model,
  className,
  variant = "default",
}: {
  model?: string
  className?: string
} & Pick<React.ComponentProps<typeof Button>, "variant">) {
  const { start, starting } = useNewProject()

  return (
    <Button
      disabled={starting}
      onClick={() => start(model)}
      className={className}
      variant={variant}
    >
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
  const choice = useModelChoice()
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
          <div className="flex w-full min-w-0 items-center gap-2 md:w-auto">
            <ModelSelect choice={choice} />
            <NewProjectLauncher model={choice.model} />
          </div>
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
            action: <NewProjectLauncher model={choice.model} variant="outline" />,
          }}
          filteredEmpty="No projects match this filter."
        />
      </QueryBoundary>
    </ListShell>
  )
}
