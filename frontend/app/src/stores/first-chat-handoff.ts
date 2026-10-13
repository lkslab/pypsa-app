/**
 * Hands the zero-projects landing composer's freshly created project and
 * session to `ProjectAssistantPanel` on mount, matched by project id so a
 * stale entry from an abandoned navigation never attaches to the wrong
 * project. Kept in memory only, so a refresh between navigate and mount loses
 * the pending message, an accepted limitation. Lives under `stores/` rather
 * than the assistant feature so the landing gate can import it without
 * pulling in the barrel's lazily-split `ProjectAssistantPanel`.
 */
import { create } from "zustand"
import type { SkillName } from "@/lib/api/client"

export interface FirstChatHandoff {
  projectId: string
  sessionId: string
  message: { content: string; skill: SkillName | null }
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
