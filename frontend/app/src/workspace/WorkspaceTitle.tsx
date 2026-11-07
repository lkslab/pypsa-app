/**
 * The workspace's tab title, mounted beside UrlSync. UrlSync owns the URL, this
 * owns document.title: the focused group's active tab over the project name.
 */
import type { ReactElement } from "react"
import { useParams } from "react-router"
import { useDocumentTitle } from "@/lib/document-title"
import { useProject } from "@/lib/api/queries"
import { kindOf, type TabDescriptor } from "./kinds"
import { activeEntry, focusedGroup, useTabStore } from "./store"

/** One per kind (keyed by it), so the kind's name hook set is stable across renders. */
function TabTitle({ desc, projectId }: { desc: TabDescriptor; projectId: string | undefined }) {
  const { data: project } = useProject(projectId)
  const tabName = kindOf(desc).useName(desc)
  // An unnamed tab leaves the title to the project rather than announcing that something is loading.
  useDocumentTitle(tabName ? [tabName, project?.name].filter(Boolean).join(" · ") : project?.name)
  return null
}

function ProjectTitle({ projectId }: { projectId: string | undefined }) {
  const { data: project } = useProject(projectId)
  useDocumentTitle(project?.name)
  return null
}

export function WorkspaceTitle(): ReactElement {
  const { projectId } = useParams()
  const desc = useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
  return desc ? (
    <TabTitle key={desc.kind} desc={desc} projectId={projectId} />
  ) : (
    <ProjectTitle projectId={projectId} />
  )
}
