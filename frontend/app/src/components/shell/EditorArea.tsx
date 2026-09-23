import { lazy, Suspense } from "react"
import { matchPath, useLocation } from "react-router"
import { PageSkeleton } from "@/components/skeletons"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { focusedGroupIdOf, groupsOf, isEditorEmpty, resolvePage, resolveTab, useTabStore } from "@/stores/tabs"
import { EditorGroup, EmptyEditor } from "./EditorGroup"
import { useTabDropMonitor } from "./use-tab-drop"

const ProjectOverview = lazy(() => import("@/features/projects/ProjectOverview"))
const RunPage = lazy(() => import("@/features/runs/RunPage"))

/**
 * The editor groups: one full-size, or two side by side. A location the store
 * doesn't speak for (an unresolvable URL) renders as "not found" in the focused
 * group, without touching the URL — a stale link should say so, not silently
 * land somewhere else.
 */
export function EditorArea() {
  useTabDropMonitor()
  const groups = useTabStore(groupsOf)
  const focusedGroupId = useTabStore(focusedGroupIdOf)
  const editorEmpty = useTabStore(isEditorEmpty)
  const { pathname, search } = useLocation()
  const page = resolvePage(pathname, search)
  // The project root is the empty workspace's own projection, and a resolved
  // page is its own route, neither counts as a bad URL.
  const notFound = !page && !matchPath("/projects/:projectId", pathname) && !resolveTab(pathname, search)
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId

  // A resolved page replaces the editor groups outright, no tab strip.
  if (page) {
    return (
      <Suspense fallback={<PageSkeleton />}>
        {page.page.kind === "run" ? (
          <RunPage key={page.page.runId} projectId={page.projectId} runId={page.page.runId} />
        ) : (
          <ProjectOverview projectId={page.projectId} section={page.page.section} />
        )}
      </Suspense>
    )
  }

  // An empty editor on a project route shows what the project holds instead of
  // a bare placeholder. The placeholder itself is reserved for no project at all.
  if (editorEmpty && projectId) {
    return (
      <Suspense fallback={<PageSkeleton />}>
        <ProjectOverview projectId={projectId} />
      </Suspense>
    )
  }

  // No groups at all means no project is active yet, so the column has nothing
  // to lay out and says what it would hold instead.
  if (groups.length === 0) return <EmptyEditor />
  if (groups.length === 1) {
    return <EditorGroup group={groups[0]} notFound={notFound} />
  }

  const [left, right] = groups
  return (
    // Keyed by the group ids: a fresh split starts at 50/50 rather than
    // inheriting the layout of a split that no longer exists.
    <ResizablePanelGroup key={`${left.id}+${right.id}`} orientation="horizontal" className="h-full">
      <ResizablePanel id={left.id} minSize="20%">
        <EditorGroup group={left} notFound={notFound && left.id === focusedGroupId} />
      </ResizablePanel>
      <ResizableHandle />
      <ResizablePanel id={right.id} minSize="20%">
        <EditorGroup group={right} notFound={notFound && right.id === focusedGroupId} />
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
