/**
 * Cross-panel intent to start a new chat, for a trigger outside the assistant
 * panel (ProjectOverview's own Start chat action). Setting it and opening the
 * chat panel happen together, since a "New chat" request with the chat hidden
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
