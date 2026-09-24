/**
 * The one tabbed surface of the app, mounted under a project. Editor groups with
 * split view on the left, the chat on the right. The project tree lives in the
 * app sidebar. Everything else in the app is an ordinary routed page.
 */
import { lazy } from "react"
import { useLocation, useParams } from "react-router"
import { UrlSync } from "@/components/shell/UrlSync"
import { overviewPath, useProjectMembership } from "@/lib/open"
import { runLabel } from "@/lib/run-label"
import { resolvePage } from "@/stores/tabs"
import { EditorColumn } from "./EditorColumn"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { useAuth } from "@/stores/auth"
import { useProject, useRun } from "@/lib/api/queries"
import { useBreadcrumb, type BreadcrumbSegment } from "@/stores/breadcrumb"

const ProjectAssistantPanel = lazy(() => import("@/features/assistant/ProjectAssistantPanel"))

/**
 * The router bridge for this project's workspace. It names the active project
 * and carries the project's membership test into the sync, so only the
 * project's own artifacts ever become tabs.
 */
export function ProjectUrlSync() {
  const { projectId } = useParams()
  const member = useProjectMembership(projectId)
  return <UrlSync member={member} />
}

export default function WorkspaceShell() {
  const { projectId } = useParams()
  const { pathname, search } = useLocation()
  const { data: project } = useProject(projectId)
  const { runsEnabled } = useAuth()

  // A child's useBreadcrumb would be overwritten by this effect, so every
  // workspace page's crumbs are published from here, the one place that owns
  // the header breadcrumb for the whole workspace route.
  const page = resolvePage(pathname, search)
  const runId = page?.page.kind === "run" ? page.page.runId : undefined
  const { data: run } = useRun(runsEnabled ? runId : undefined)

  let crumbs: BreadcrumbSegment[] = []
  if (project && projectId) {
    crumbs = runId
      ? [
          { label: project.name, href: `/projects/${projectId}` },
          { label: "Runs", href: overviewPath(projectId, "runs") },
          { label: run ? runLabel(run.configfile, run.workflow) : "…" },
        ]
      : [{ label: project.name }]
  }
  useBreadcrumb(crumbs)

  return (
    <div className="flex h-full flex-col">
      <ProjectUrlSync />
      <WorkspaceTitle />
      {projectId && (
        <WorkspaceFrame
          chat={({ fill }) => <ProjectAssistantPanel projectId={projectId} fill={fill} />}
        >
          <EditorColumn projectId={projectId} />
        </WorkspaceFrame>
      )}
    </div>
  )
}
