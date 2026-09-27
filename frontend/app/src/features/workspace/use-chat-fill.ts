/**
 * Whether the editor has no open tabs, the one state where the chat fills the
 * whole frame and cannot be hidden, shared by WorkspaceFrame and ChatToggle so
 * they never disagree. Split from WorkspaceFrame.tsx so the hook can be
 * imported on its own without pulling in JSX, which would trip the
 * fast-refresh only-export-components lint rule.
 */
import { isEditorEmpty, useTabStore } from "@/stores/tabs"

export function useChatFill(): boolean {
  return useTabStore(isEditorEmpty)
}
