/**
 * The one control that files an object under a project. Attach, move and detach
 * are the same act from the user's side, so they are one menu rather than three
 * commands, and the menu is also where an attached object is opened in the
 * workspace it belongs to.
 *
 * A project decides the reach of what it holds, so handing a private object to
 * a public project is a publish. That one path confirms first, through the
 * dialog host rather than state here, since a row menu's content unmounts on
 * close and a confirm nested inside it would vanish with the menu.
 *
 * `AssignProjectMenu` is the header-button variant for page headers.
 * `AssignProjectItems` is the submenu variant for row and overflow menus.
 */
import { useMemo } from "react"
import { Folder, FolderOpen } from "lucide-react"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import type { ProjectResponse, Visibility } from "@/lib/api/client"
import { useAssignProject, useProjects, type ProjectMemberKind } from "@/lib/api/queries"
import { projectPath } from "@/features/workspace/open"
import { useAuth } from "@/stores/auth"
import { useNavigate } from "react-router"
import { showDialog } from "@/stores/dialogs"
import { cn } from "@/lib/utils"

/** The facet value standing for rows filed under no project at all. */
export const NO_PROJECT = "none"

/** Projects by id, for naming one. Includes the ones the caller can only read. */
export function useProjectLookup(): Map<string, ProjectResponse> {
  const projects = useProjects().data?.data
  return useMemo(() => new Map((projects ?? []).map((p) => [p.id, p])), [projects])
}

/**
 * The projects something can actually be filed under. The list answers with
 * other people's public projects too, and attaching to one is refused, so the
 * menu offers only what the caller owns. Single-user mode owns everything.
 */
export function useOwnProjects(): ProjectResponse[] {
  const projects = useProjects().data?.data
  const { user } = useAuth()
  return useMemo(
    () => (projects ?? []).filter((p) => !user || p.user_id === user.id),
    [projects, user],
  )
}

/** Facet options: every project the caller has, plus the unassigned rows. */
export function useProjectFacetOptions() {
  const projects = useProjects().data?.data
  return useMemo(
    () => [
      ...(projects ?? []).map((p) => ({ value: p.id, label: p.name })),
      { value: NO_PROJECT, label: "No project" },
    ],
    [projects],
  )
}

/** The project column's cell. An id says nothing to a reader, so it names the project. */
export function ProjectCell({ projectId }: { projectId?: string | null }) {
  const lookup = useProjectLookup()
  return <>{(projectId && lookup.get(projectId)?.name) || "–"}</>
}

/**
 * What an object's reach reads as. The visibility is the effective one the
 * server reports. The project is named because it is what decides it.
 */
export const reachLabel = (visibility: Visibility, projectName?: string) =>
  `${visibility === "public" ? "Public" : "Private"}${projectName ? ` via ${projectName}` : ""}`

/** Where an attached object opens inside its project workspace. */
function openPath(kind: ProjectMemberKind, projectId: string, objectId: string): string {
  if (kind === "network") return projectPath(projectId, { kind: "network", networkId: objectId })
  // Runs and sessions have no tab of their own, so the workspace itself is it.
  return `/projects/${projectId}`
}

interface AssignTarget {
  kind: ProjectMemberKind
  objectId: string
  projectId: string | null | undefined
  /** The object's reach as the server reports it, project override included. */
  effectiveVisibility?: Visibility | null
}

/** The move/detach/publish logic shared by the header button and the row submenu. */
function useAssignActions({ kind, objectId, projectId, effectiveVisibility }: AssignTarget) {
  const assign = useAssignProject()
  // The hook reports its own failures, so the rejection is swallowed here and
  // callers get a promise they can wait on.
  const move = (target: string | null) =>
    assign.mutateAsync({ kind, id: objectId, projectId: target }).catch(() => {})

  /**
   * The object states the reach it has now, so only a private one has something
   * to lose to a public project.
   */
  const wouldPublish = (target: ProjectResponse) =>
    target.visibility === "public" && effectiveVisibility === "private"

  const choose = (project: ProjectResponse) => {
    if (project.id === projectId) return
    if (wouldPublish(project))
      showDialog({ kind: "assignToPublicProject", memberKind: kind, objectId, project })
    else move(project.id)
  }

  const detach = () => projectId && move(null)

  return { choose, detach }
}

/** The list of project choices, shared by the header dropdown and the row submenu. */
function AssignMenuItems({
  kind,
  objectId,
  projectId,
  choose,
  detach,
}: AssignTarget & { choose: (project: ProjectResponse) => void; detach: () => void }) {
  const projects = useOwnProjects()
  const navigate = useNavigate()
  return (
    <>
      {projects.map((p) => (
        <DropdownMenuItem key={p.id} onClick={() => choose(p)} disabled={p.id === projectId}>
          <Folder className="size-4" />
          {p.name}
        </DropdownMenuItem>
      ))}
      <DropdownMenuItem onClick={detach} disabled={!projectId}>
        No project
      </DropdownMenuItem>
      {projectId && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem onClick={() => navigate(openPath(kind, projectId, objectId))}>
            <FolderOpen className="size-4" />
            Open in project
          </DropdownMenuItem>
        </>
      )}
    </>
  )
}

export function AssignProjectMenu({
  kind,
  objectId,
  projectId,
  effectiveVisibility,
  className,
  showLabel = true,
}: AssignTarget & {
  className?: string
  showLabel?: boolean
}) {
  const lookup = useProjectLookup()
  const { choose, detach } = useAssignActions({ kind, objectId, projectId, effectiveVisibility })

  const current = projectId ? lookup.get(projectId) : undefined
  const label = current ? `Project: ${current.name}` : "Move to project"

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          showLabel ? (
            <Button variant="ghost" size="sm" className={cn("gap-1.5", className)} aria-label={label} />
          ) : (
            <IconButton label={label} className={className} />
          )
        }
      >
        <Folder className="size-3.5" />
        {showLabel && <span className="truncate">{current?.name ?? "Project"}</span>}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <AssignMenuItems
          kind={kind}
          objectId={objectId}
          projectId={projectId}
          choose={choose}
          detach={detach}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** The submenu variant for row and overflow menus, a `DropdownMenuSub` inside their `DropdownMenuContent`. */
export function AssignProjectItems({ kind, objectId, projectId, effectiveVisibility }: AssignTarget) {
  const lookup = useProjectLookup()
  const { choose, detach } = useAssignActions({ kind, objectId, projectId, effectiveVisibility })

  const current = projectId ? lookup.get(projectId) : undefined
  const label = current ? `Project: ${current.name}` : "Move to project"

  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>
        <Folder className="size-4" />
        {label}
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent>
        <AssignMenuItems
          kind={kind}
          objectId={objectId}
          projectId={projectId}
          choose={choose}
          detach={detach}
        />
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  )
}
