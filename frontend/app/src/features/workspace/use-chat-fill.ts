/**
 * Whether the editor is empty and the active project has nothing in it yet, the
 * one state where the chat fills the whole frame and cannot be hidden, shared
 * by WorkspaceFrame, EditorColumn (the runs pane never shows here either, since
 * there is nothing else to look at yet) and ChatToggle so they never disagree.
 * A run page is exempt, since it addresses one specific artifact rather than
 * the project's aggregate contents, so it must render (or its own
 * error/redirect state) even when a mis-filed link names a project the run
 * does not otherwise appear to belong to. Split from WorkspaceFrame.tsx so the
 * hook can be imported on its own without pulling in JSX, which would trip
 * the fast-refresh only-export-components lint rule.
 */
import { matchPath, useLocation } from "react-router"
import { useProjectContents } from "@/lib/api/queries"
import { isEditorEmpty, resolvePage, useTabStore } from "@/stores/tabs"

/** The four lists `useProjectContents` returns, all empty for an untouched project. */
const CONTENT_LISTS = ["networks", "runs", "reports", "sessions"] as const

export function useChatFill(): boolean {
  const editorEmpty = useTabStore(isEditorEmpty)
  const { pathname, search } = useLocation()
  const projectId = matchPath("/projects/:projectId/*", pathname)?.params.projectId
  const { data: contents, isLoading } = useProjectContents(projectId)
  if (resolvePage(pathname, search)?.page.kind === "run") return false
  const untouched = isLoading || !contents || CONTENT_LISTS.every((key) => contents[key].length === 0)
  return editorEmpty && untouched
}
