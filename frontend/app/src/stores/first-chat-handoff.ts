/**
 * The zero-projects landing composer creates its project and session before
 * any `ProjectAssistantPanel` exists to hold them, so the pair is handed over
 * here rather than through a prop: the landing writes it and navigates to the
 * new project, whose panel picks it up on mount (matching it by project id,
 * since a stale entry from an abandoned navigation must never attach itself
 * to the wrong project) and clears it once consumed. Kept in memory only,
 * deliberately not persisted to sessionStorage: a refresh between the
 * navigate and the panel's mount effect loses the pending message, landing
 * on an empty session rather than replaying it - a narrow window accepted as
 * a limitation rather than taking on that persistence.
 * Lives under `stores/` rather than the assistant feature so the landing
 * gate (`App.tsx`, part of the entry chunk) can import it directly without
 * pulling the barrel's lazily-split `ProjectAssistantPanel` into that chunk.
 */
import { create } from "zustand"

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
