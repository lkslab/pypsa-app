/**
 * Whether the editor has no open tabs, the one state where the chat fills the
 * whole frame and cannot be hidden, shared by WorkspaceFrame and ChatToggle so
 * they never disagree.
 * A run page is exempt, since it addresses one specific artifact rather than
 * the project's aggregate contents, so it must render (or its own
 * error/redirect state) even when a mis-filed link names a project the run
 * does not otherwise appear to belong to. Split from WorkspaceFrame.tsx so the
 * hook can be imported on its own without pulling in JSX, which would trip
 * the fast-refresh only-export-components lint rule.
 */
import { useLocation } from "react-router"
import { isEditorEmpty, resolvePage, useTabStore } from "@/stores/tabs"

export function useChatFill(): boolean {
  const editorEmpty = useTabStore(isEditorEmpty)
  const { pathname } = useLocation()
  return editorEmpty && resolvePage(pathname)?.page.kind !== "run"
}
