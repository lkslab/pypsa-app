/**
 * Cross-panel intent to start a new chat, for a trigger outside the assistant
 * panel (e.g. the palette's New chat action). Setting it and opening the
 * chat panel happen together, since a New chat request with the chat hidden
 * would be lost.
 */
import { create } from "zustand"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

interface NewChatIntentStore {
  projectId: string | null
  request: (projectId: string) => void
  clear: () => void
}

export const useNewChatIntent = create<NewChatIntentStore>((set) => ({
  projectId: null,
  request: (projectId) => set({ projectId }),
  clear: () => set({ projectId: null }),
}))

/** Ask the project's chat panel to open its empty new-chat composer. */
export function requestNewChat(projectId: string): void {
  useNewChatIntent.getState().request(projectId)
  useWorkspaceLayout.getState().show("chat")
}

/**
 * The zero-projects landing composer creates its project and session before
 * any `ProjectAssistantPanel` exists to hold them, so the pair is handed over
 * here rather than through a prop: the landing writes it and navigates to the
 * new project, whose panel picks it up on mount (matching it by project id,
 * since a stale entry from an abandoned navigation must never attach itself
 * to the wrong project) and clears it once consumed.
 */
export interface FirstChatHandoff {
  projectId: string
  sessionId: string
  message: string
}

interface FirstChatHandoffStore {
  handoff: FirstChatHandoff | null
  set: (handoff: FirstChatHandoff) => void
  clear: () => void
}

export const useFirstChatHandoff = create<FirstChatHandoffStore>((set) => ({
  handoff: null,
  set: (handoff) => set({ handoff }),
  clear: () => set({ handoff: null }),
}))
