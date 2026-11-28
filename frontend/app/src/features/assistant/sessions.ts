/** Which chat session each project shows: an id, null for the new-chat composer, absent for the latest. */
import { useEffect, useRef } from "react"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { projectFilterQ, useAgentSessions } from "@/lib/api/queries"
import type { AgentSessionSummary } from "@/lib/api/types"
import { isRecord, persisted } from "@/lib/persisted"
import { useAuth } from "@/stores/auth"
import { showChat } from "@/workspace/actions"

export interface ActiveSessionsState {
  /** Per project id, the chosen session; null is the new-chat composer, absent the latest session. */
  activeSessions: Record<string, string | null>
  /** Per project id, a message waiting for the mounted chat surface to send it; never persisted. */
  pendingMessage: Record<string, string>
  setActiveSession: (projectId: string, sessionId: string) => void
  startNewChat: (projectId: string) => void
  setPendingMessage: (projectId: string, text: string | null) => void
}

type SessionsData = Pick<ActiveSessionsState, "activeSessions">

/** Keep non-empty string ids and null, everything else falls back to the default. */
export function parseSessions(raw: unknown): SessionsData {
  const p = isRecord(raw) ? raw : {}
  const activeSessions: Record<string, string | null> = {}
  if (isRecord(p.activeSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.activeSessions)) {
      if (sessionId === null || (typeof sessionId === "string" && sessionId))
        activeSessions[projectId] = sessionId
    }
  }
  return { activeSessions }
}

export const useActiveSessions = create<ActiveSessionsState>()(
  persist(
    (set) => ({
      activeSessions: {},
      pendingMessage: {},

      setPendingMessage: (projectId, text) =>
        set((s) => {
          const { [projectId]: _drop, ...rest } = s.pendingMessage
          return { pendingMessage: text === null ? rest : { ...rest, [projectId]: text } }
        }),

      setActiveSession: (projectId, sessionId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: sessionId } })),

      startNewChat: (projectId) =>
        set((s) => ({ activeSessions: { ...s.activeSessions, [projectId]: null } })),
    }),
    persisted<ActiveSessionsState, SessionsData>(
      "pypsa-assistant-sessions",
      parseSessions,
      (s) => ({
        activeSessions: s.activeSessions,
      }),
    ),
  ),
)

/** Ask the project's chat to show its empty composer, and show the chat. */
export function requestNewChat(projectId: string): void {
  useActiveSessions.getState().startNewChat(projectId)
  showChat()
}

/** Ask the project's chat to send `text` as a user turn, and show the chat. */
export function requestChatMessage(projectId: string, text: string): void {
  useActiveSessions.getState().setPendingMessage(projectId, text)
  showChat()
}

/**
 * Hands a project's requested message (`requestChatMessage`) to `take` once `ready`,
 * clearing it first. The only reader of `pendingMessage`. The entry is read when
 * the effect runs, not at render, so a re-run never takes the same message twice.
 */
export function useRequestedMessage(
  projectId: string,
  ready: boolean,
  take: (text: string) => void,
): void {
  const takeRef = useRef(take)
  takeRef.current = take
  const pending = useActiveSessions((s) => s.pendingMessage[projectId])
  useEffect(() => {
    if (!ready || pending === undefined) return
    const { pendingMessage, setPendingMessage } = useActiveSessions.getState()
    const text = pendingMessage[projectId]
    if (text === undefined) return
    setPendingMessage(projectId, null)
    takeRef.current(text)
  }, [projectId, ready, pending])
}

/**
 * The session id to show: null is the composer; undefined is pending, a remembered or absent choice
 * waiting on the list; a gone choice falls back to the latest.
 * A remembered id is only honoured once the list carries it, so its view is never read for a session that may be gone.
 */
export function resolveActiveSession(
  choice: string | null | undefined,
  sessions: AgentSessionSummary[] | undefined,
): string | null | undefined {
  if (choice === null) return null
  if (choice !== undefined && sessions?.some((s) => s.id === choice)) return choice
  if (!sessions) return undefined
  return sessions[0]?.id ?? null
}

/** A project's session list and the id its choice resolves to. */
export function useProjectSessions(projectId: string | undefined): {
  sessions: AgentSessionSummary[] | undefined
  activeId: string | null | undefined
} {
  const { mode } = useAuth()
  const choice = useActiveSessions((s) => (projectId ? s.activeSessions[projectId] : undefined))
  const { data: sessions } = useAgentSessions(projectId ? projectFilterQ(projectId) : undefined, {
    enabled: !!projectId && mode !== "loading",
  })
  return { sessions, activeId: resolveActiveSession(choice, sessions) }
}
