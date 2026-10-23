/**
 * Cross-panel intent to send one message into a project's chat, for a trigger
 * outside the assistant panel (a Results board's Adjust prompt). The panel for
 * that project sends it into its open session, or makes one first. Setting it
 * and showing the chat happen together, as `new-chat.ts` does, since a message
 * sent with the chat hidden would be answered unseen.
 */
import { create } from "zustand"
import { showChat } from "@/stores/mobile-view"

export interface ChatMessageIntent {
  projectId: string
  message: string
}

interface ChatMessageIntentStore {
  intent: ChatMessageIntent | null
  request: (projectId: string, message: string) => void
  clear: () => void
}

export const useChatMessageIntent = create<ChatMessageIntentStore>((set) => ({
  intent: null,
  request: (projectId, message) => set({ intent: { projectId, message } }),
  clear: () => set({ intent: null }),
}))

/** Ask the project's chat panel to send `message` as the reader's next turn. */
export function requestChatMessage(projectId: string, message: string): void {
  useChatMessageIntent.getState().request(projectId, message)
  showChat()
}
