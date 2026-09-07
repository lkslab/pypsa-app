/**
 * The one tabbed surface of the app, mounted under a project. Editor groups with
 * split view on the left, the chat on the right. The project tree lives in the
 * app sidebar. Everything else in the app is an ordinary routed page.
 */
import { lazy } from "react"
import { useParams } from "react-router"
import { EditorArea } from "@/components/shell/EditorArea"
import { UrlSync } from "@/components/shell/UrlSync"
import { useProjectMembership } from "@/lib/open"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { useProject } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"
import { useBreadcrumb } from "@/stores/breadcrumb"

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
  const { agentEnabled } = useAuth()
  const { data: project } = useProject(projectId)

  // The project's name in the header crumb, nothing while it loads.
  useBreadcrumb(project ? [{ label: project.name }] : [])

  return (
    <div className="flex h-full flex-col">
      <ProjectUrlSync />
      <WorkspaceTitle />
      {projectId && (
        <WorkspaceFrame
          chat={
            agentEnabled
              ? ({ fill }) => <ProjectAssistantPanel projectId={projectId} fill={fill} />
              : undefined
          }
        >
          <EditorArea />
        </WorkspaceFrame>
      )}
    </div>
  )
}
