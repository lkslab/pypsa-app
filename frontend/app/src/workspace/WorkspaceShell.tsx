/**
 * The one tabbed surface of the app, mounted under a project. Editor groups with
 * split view on the left, the chat on the right. The project tree lives in the
 * app sidebar. Everything else in the app is an ordinary routed page.
 */
import { useEffect, type ReactNode } from "react"
import { useParams } from "react-router"
import { EditorArea } from "./EditorArea"
import { UrlSync } from "./UrlSync"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { NotFound } from "@/components/NotFound"
import { isNotFound } from "@/lib/api/client"
import { useProject } from "@/lib/api/queries"
import { removeProject } from "./close"
import { useBreadcrumb, type BreadcrumbSegment } from "@/stores/breadcrumb"

export default function WorkspaceShell({
  chat,
}: {
  chat: (projectId: string, opts: { fill: boolean }) => ReactNode
}) {
  const { projectId } = useParams()
  const { data: project, error } = useProject(projectId)
  const gone = isNotFound(error)

  // A project that 404s has no workspace left to keep.
  useEffect(() => {
    if (gone && projectId) removeProject(projectId)
  }, [gone, projectId])

  // A child's useBreadcrumb would be overwritten by this effect, so the
  // workspace's crumbs are published from here, the one place that owns the
  // header breadcrumb for the whole workspace route.
  const crumbs: BreadcrumbSegment[] = project ? [{ label: project.name }] : []
  useBreadcrumb(crumbs)

  if (gone) return <NotFound variant="link" />

  return (
    <div className="flex h-full flex-col">
      <UrlSync />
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
