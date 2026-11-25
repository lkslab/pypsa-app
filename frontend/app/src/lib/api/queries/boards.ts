/** A scope's board: the figures placed on it, read, and entries removed or restored. */
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { api, unwrapSchema } from "../client"
import type { components } from "../schema"
import type { Board, ScopeKind } from "../types"

type AddEntry = components["schemas"]["AddEntry"]
type BoardOrder = components["schemas"]["BoardOrder"]
import { useRecordVersion } from "./networks"
import { gated, showApiError, type ReadOptions } from "./shared"

export const boardKeys = {
  all: (projectId: string) => ["boards", projectId],
  /** Prefix covering every version of one scope's board, for mutations to write through. */
  scope: (projectId: string, kind: ScopeKind, scopeId: string) => [
    "boards",
    projectId,
    kind,
    scopeId,
  ],
  board: (projectId: string, kind: ScopeKind, scopeId: string, version: string | null) => [
    ...boardKeys.scope(projectId, kind, scopeId),
    version,
  ],
}

export const boardQuery = (
  projectId: string,
  kind: ScopeKind,
  scopeId: string,
  version: string | null,
) =>
  queryOptions({
    queryKey: boardKeys.board(projectId, kind, scopeId, version),
    // The client turns focus refetching off, but a board is where new figures show up.
    refetchOnWindowFocus: true,
    queryFn: async ({ signal }) =>
      unwrapSchema<Board>(
        await api.GET("/api/v1/projects/{project_id}/boards/{scope_kind}", {
          signal,
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId },
          },
        }),
      ),
  })

/** Only a network board reads the listing for its version, a run's comes from the board response. */
export function useBoard(
  projectId: string,
  kind: ScopeKind,
  scopeId: string,
  opts?: ReadOptions & { refetchInterval?: number | false },
) {
  const { refetchInterval, ...read } = opts ?? {}
  const { ready, version } = useRecordVersion(
    kind === "network" ? projectId : undefined,
    scopeId,
    read,
  )
  const query = boardQuery(projectId, kind, scopeId, kind === "network" ? version : null)
  return useQuery({
    ...query,
    placeholderData: keepPreviousData,
    refetchInterval,
    ...gated(query, read, kind === "network" ? ready : true),
  })
}

/** Remove one entry. The returned board replaces the cached one. */
export function useRemoveBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrapSchema<Board>(
        await api.DELETE("/api/v1/projects/{project_id}/boards/{scope_kind}/entries/{entry_id}", {
          params: {
            path: { project_id: projectId, scope_kind: kind, entry_id: entryId },
            query: { scope_id: scopeId },
          },
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}

/** Restore a removed entry by its slug. The returned board replaces the cached one. */
export function useRestoreBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (slug: string) =>
      unwrapSchema<Board>(
        await api.POST("/api/v1/projects/{project_id}/boards/{scope_kind}/restore", {
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId, slug },
          },
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}

/** Pin a chart definition on a board. The returned board replaces the cached one. */
export function useAddBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AddEntry) =>
      unwrapSchema<Board>(
        await api.POST("/api/v1/projects/{project_id}/boards/{scope_kind}/entries", {
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId },
          },
          body,
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}

/** Set the entry order of a board. The returned board replaces the cached one. */
export function useReorderBoard(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: BoardOrder) =>
      unwrapSchema<Board>(
        await api.PUT("/api/v1/projects/{project_id}/boards/{scope_kind}/order", {
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId },
          },
          body,
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}
