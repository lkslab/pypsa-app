/**
 * The console's session list, the app/model/persona lookups the New session
 * dialog draws its Selects from, and session creation itself.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "react-router"
import { api, unwrap, type NewSessionRequest } from "@/lib/api/client"
import { keys, type SessionFilters } from "./keys"

export function useSessions(filters: SessionFilters = {}) {
  return useQuery({
    queryKey: keys.sessions(filters),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions", {
          params: { query: { batch: filters.batch, status: filters.status } },
        }),
      ),
  })
}

/** A project row as the app returns it, forwarded almost verbatim. Only `id` and `name` are used. */
export interface ConsoleProject {
  id: string
  name: string | null
}

function asProject(row: Record<string, unknown>): ConsoleProject {
  return { id: String(row.id), name: typeof row.name === "string" ? row.name : null }
}

/** The app's projects, for the New session dialog's project Select. */
export function useProjects() {
  return useQuery({
    queryKey: keys.projects(),
    queryFn: async () => unwrap(await api.GET("/api/projects")).map(asProject),
  })
}

/** The models the assistant can be started with, for the New session dialog's model Select. */
export function useModels() {
  return useQuery({
    queryKey: keys.models(),
    queryFn: async () => unwrap(await api.GET("/api/models")),
  })
}

/** The packaged act-as-user candidates, for the New session dialog's persona tab. */
export function usePersonas() {
  return useQuery({
    queryKey: keys.personas(),
    queryFn: async () => unwrap(await api.GET("/api/personas")),
  })
}

/** Where a new session's opener comes from, typed free text or a packaged persona. */
export type SessionOpener = { kind: "text"; text: string } | { kind: "persona"; key: string }

export type CreateSessionInput = NewSessionRequest & { opener: SessionOpener }

/**
 * Creates a session and navigates straight to it, carrying the opener in router
 * state so the session page (a later phase) can seed the first turn from it.
 * This is the one place that decides where a freshly created session goes.
 */
export function useCreateSession() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ opener, ...body }: CreateSessionInput) => {
      const row = unwrap(await api.POST("/api/sessions", { body }))
      return { row, opener }
    },
    onSuccess: ({ row, opener }) => {
      qc.invalidateQueries({ queryKey: keys.sessions() })
      navigate(`/sessions/${row.id}`, { state: { opener } })
    },
  })
}
