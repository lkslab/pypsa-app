/** Which chat session each project shows: an id, null for the new-chat composer, absent for the latest. */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { projectFilterQ, useAgentSessions } from "@/lib/api/queries"
import type { AgentSessionSummary } from "@/lib/api/client"
import { isRecord, persisted } from "@/lib/persisted"
import { useAuth } from "@/stores/auth"
import { showChat } from "@/workspace/actions"

export interface ActiveSessionsState {
  /** Per project id, the chosen session; null is the new-chat composer, absent the latest session. */
  activeSessions: Record<string, string | null>
  setActiveSession: (projectId: string, sessionId: string) => void
  startNewChat: (projectId: string) => void
}

type SessionsData = Pick<ActiveSessionsState, "activeSessions">

/** Keep non-empty string ids and null, everything else falls back to the default. */
export function parseSessions(raw: unknown): SessionsData {
  const p = isRecord(raw) ? raw : {}
  const activeSessions: Record<string, string | null> = {}
  if (isRecord(p.activeSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.activeSessions)) {
      if (sessionId === null || (typeof sessionId === "string" && sessionId)) activeSessions[projectId] = sessionId
    }
  }
  return { activeSessions }
}

export const useActiveSessions = create<ActiveSessionsState>()(
  persist(
    (set) => ({
      activeSessions: {},

      setActiveSession: (projectId, sessionId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: sessionId } })),

      startNewChat: (projectId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: null } })),
    }),
    persisted<ActiveSessionsState, SessionsData>("pypsa-assistant-sessions", parseSessions, (s) => ({
      activeSessions: s.activeSessions,
    })),
  ),
)

/** Ask the project's chat to show its empty composer, and show the chat. */
export function requestNewChat(projectId: string): void {
  useActiveSessions.getState().startNewChat(projectId)
  showChat()
}

/** The session id to show: null is the composer; a gone or absent choice falls back to the latest. */
export function resolveActiveSession(
  choice: string | null | undefined,
  sessions: AgentSessionSummary[] | undefined,
): string | null {
  if (choice === null) return null
  if (choice !== undefined && (!sessions || sessions.some((s) => s.id === choice))) return choice
  return sessions?.[0]?.id ?? null
}

/** A project's session list and the id its choice resolves to. */
export function useProjectSessions(projectId: string | undefined): {
  sessions: AgentSessionSummary[] | undefined
  activeId: string | null
} {
  const { mode } = useAuth()
  const choice = useActiveSessions((s) => (projectId ? s.activeSessions[projectId] : undefined))
  const { data: sessions } = useAgentSessions(
    projectId ? projectFilterQ(projectId) : undefined,
    !!projectId && mode !== "loading",
  )
  return { sessions, activeId: resolveActiveSession(choice, sessions) }
}
