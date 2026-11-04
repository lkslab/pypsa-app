/**
 * The one tabbed surface of the app, mounted under a project. Editor groups with
 * split view on the left, the chat on the right. The project tree lives in the
 * app sidebar. Everything else in the app is an ordinary routed page.
 */
import type { ReactNode } from "react"
import { useParams } from "react-router"
import { EditorArea } from "./EditorArea"
import { UrlSync } from "./UrlSync"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { NotFound } from "@/components/NotFound"
import { QueryBoundary } from "@/components/QueryBoundary"
import { removeProject } from "./close"

export default function WorkspaceShell({
  chat,
}: {
  chat: (projectId: string, opts: { fill: boolean }) => ReactNode
}) {
  const { projectId } = useParams()

  return (
    // A project that 404s has no workspace left to keep.
    <QueryBoundary
      resetKey={projectId}
      onNotFound={() => projectId && removeProject(projectId)}
      notFound={<NotFound variant="link" />}
    >
      <div className="flex h-full flex-col">
        <UrlSync />
        <WorkspaceTitle />
        {projectId && (
          <WorkspaceFrame chat={({ fill }) => chat(projectId, { fill })}>
            <EditorArea />
          </WorkspaceFrame>
        )}
      </div>
    </QueryBoundary>
  )
}
