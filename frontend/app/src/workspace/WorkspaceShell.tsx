/**
 * The one tabbed surface of the app, mounted under a project. Editor groups with
 * split view on the left, the chat on the right. The project tree lives in the
 * app sidebar. Everything else in the app is an ordinary routed page.
 */
import type { ReactNode } from "react"
import { useParams } from "react-router"
import { EditorArea } from "./EditorArea"
import { UrlSync } from "./UrlSync"
import { useProjectMembership } from "@/lib/open"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { useProject } from "@/lib/api/queries"
import { useBreadcrumb, type BreadcrumbSegment } from "@/stores/breadcrumb"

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

export default function WorkspaceShell({
  chat,
}: {
  chat: (projectId: string, opts: { fill: boolean }) => ReactNode
}) {
  const { projectId } = useParams()
  const { data: project } = useProject(projectId)

  // A child's useBreadcrumb would be overwritten by this effect, so the
  // workspace's crumbs are published from here, the one place that owns the
  // header breadcrumb for the whole workspace route.
  const crumbs: BreadcrumbSegment[] = project ? [{ label: project.name }] : []
  useBreadcrumb(crumbs)

  return (
    <div className="flex h-full flex-col">
      <ProjectUrlSync />
      <WorkspaceTitle />
      {projectId && (
        <WorkspaceFrame
          chat={({ fill }) => chat(projectId, { fill })}>
          <EditorArea />
        </WorkspaceFrame>
      )}
    </div>
  )
}
