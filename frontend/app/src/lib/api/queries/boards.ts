/** A scope's board: the figures placed on it, read, and entries removed or restored. */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap } from "../client"
import type { Board, ScopeKind } from "../types"
import { gated, showApiError, type ReadOptions } from "./shared"

export const boardKeys = {
  all: (projectId: string) => ["boards", projectId],
  board: (projectId: string, kind: ScopeKind, scopeId: string) => [
    "boards",
    projectId,
    kind,
    scopeId,
  ],
}

export const boardQuery = (projectId: string, kind: ScopeKind, scopeId: string) =>
  queryOptions({
    queryKey: boardKeys.board(projectId, kind, scopeId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/boards/{scope_kind}", {
          signal,
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId },
          },
        }),
      ),
  })

export function useBoard(projectId: string, kind: ScopeKind, scopeId: string, opts?: ReadOptions) {
  const query = boardQuery(projectId, kind, scopeId)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** Remove one entry; the returned board replaces the cached one. */
export function useRemoveBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}/boards/{scope_kind}/entries/{entry_id}", {
          params: {
            path: { project_id: projectId, scope_kind: kind, entry_id: entryId },
            query: { scope_id: scopeId },
          },
        }),
      ),
    onSuccess: (board: Board) => qc.setQueryData(boardKeys.board(projectId, kind, scopeId), board),
    onError: showApiError,
  })
}

/** Restore a removed entry by its slug; the returned board replaces the cached one. */
export function useRestoreBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (slug: string) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/boards/{scope_kind}/restore", {
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId, slug },
          },
        }),
      ),
    onSuccess: (board: Board) => qc.setQueryData(boardKeys.board(projectId, kind, scopeId), board),
    onError: showApiError,
  })
}
