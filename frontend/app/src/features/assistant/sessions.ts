/** Which chat session each project was last on. */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"

export interface ActiveSessionsState {
  /** Per project id, the chat session last on screen there. */
  activeSessions: Record<string, string>
  /** null forgets the project's session. */
  setActiveSession: (projectId: string, sessionId: string | null) => void
}

type SessionsData = Pick<ActiveSessionsState, "activeSessions">

/** Keep string session ids only, everything else falls back to the default. */
export function parseSessions(raw: unknown): SessionsData {
  const p = isRecord(raw) ? raw : {}
  const activeSessions: Record<string, string> = {}
  if (isRecord(p.activeSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.activeSessions)) {
      if (typeof sessionId === "string" && sessionId) activeSessions[projectId] = sessionId
    }
  }
  return { activeSessions }
}

export const useActiveSessions = create<ActiveSessionsState>()(
  persist(
    (set) => ({
      activeSessions: {},

      setActiveSession: (projectId, sessionId) =>
        set((s) => {
          if (sessionId) return { activeSessions: { ...s.activeSessions, [projectId]: sessionId } }
          if (!(projectId in s.activeSessions)) return s
          const { [projectId]: _gone, ...activeSessions } = s.activeSessions
          return { activeSessions }
        }),
    }),
    persisted<ActiveSessionsState, SessionsData>("pypsa-assistant-sessions", parseSessions, (s) => ({
      activeSessions: s.activeSessions,
    })),
  ),
)
