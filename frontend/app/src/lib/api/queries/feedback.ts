/**
 * Turn ratings and general feedback: rate/clear a message's thumbs, submit a
 * report, and the admin listing over both. A rating updates the cached session view optimistically
 * and rolls back on failure.
 */
import { keepPreviousData, queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, unwrapVoid } from "../client"
import type { ApiError } from "../errors"
import type { AgentSessionView, FeedbackCreate, FeedbackListResponse, FeedbackResponse, FeedbackTag } from "../types"
import type { paths } from "../schema"
import { agentKeys } from "./agent"
import { showApiError, type ReadOptions } from "./shared"

export const feedbackKeys = {
  list: (params: AdminFeedbackListParams) => ["feedback", params],
}

export type AdminFeedbackListParams = NonNullable<paths["/api/v1/admin/feedback"]["get"]["parameters"]["query"]>

/** Writes `rating` onto one row of the cached session view, snapshotting the previous view for rollback. */
function writeRating(
  qc: ReturnType<typeof useQueryClient>,
  sessionId: string,
  messageId: string,
  rating: 1 | -1 | null,
): AgentSessionView | undefined {
  const previous = qc.getQueryData<AgentSessionView>(agentKeys.session(sessionId))
  qc.setQueryData<AgentSessionView>(agentKeys.session(sessionId), (old) =>
    old
      ? { ...old, messages: old.messages?.map((m) => (m.id === messageId ? { ...m, rating } : m)) }
      : old,
  )
  return previous
}

function restoreRating(
  qc: ReturnType<typeof useQueryClient>,
  sessionId: string,
  previous: AgentSessionView | undefined,
) {
  if (previous) qc.setQueryData(agentKeys.session(sessionId), previous)
}

export function useRateMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation<
    FeedbackResponse,
    ApiError,
    { messageId: string; rating: 1 | -1; tags?: FeedbackTag[]; comment?: string },
    { previous: AgentSessionView | undefined }
  >({
    mutationFn: async ({ messageId, rating, tags, comment }) =>
      unwrap(
        await api.PUT("/api/v1/agent/sessions/{session_id}/messages/{message_id}/feedback", {
          params: { path: { session_id: sessionId, message_id: messageId } },
          body: { rating, tags: tags ?? [], comment: comment ?? null },
        }),
      ),
    onMutate: async ({ messageId, rating }) => {
      await qc.cancelQueries({ queryKey: agentKeys.session(sessionId) })
      return { previous: writeRating(qc, sessionId, messageId, rating) }
    },
    onError: (error, _vars, context) => {
      restoreRating(qc, sessionId, context?.previous)
      showApiError(error)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: agentKeys.session(sessionId) })
    },
  })
}

export function useClearRating(sessionId: string) {
  const qc = useQueryClient()
  return useMutation<
    void,
    ApiError,
    { messageId: string },
    { previous: AgentSessionView | undefined }
  >({
    mutationFn: async ({ messageId }) =>
      unwrapVoid(
        await api.DELETE("/api/v1/agent/sessions/{session_id}/messages/{message_id}/feedback", {
          params: { path: { session_id: sessionId, message_id: messageId } },
        }),
      ),
    onMutate: async ({ messageId }) => {
      await qc.cancelQueries({ queryKey: agentKeys.session(sessionId) })
      return { previous: writeRating(qc, sessionId, messageId, null) }
    },
    onError: (error, _vars, context) => {
      restoreRating(qc, sessionId, context?.previous)
      showApiError(error)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: agentKeys.session(sessionId) })
    },
  })
}

/** A general report (bug, idea, or other), unrelated to any message. The
 * caller (the feedback dialog) owns the success toast and dialog close, since
 * a submit failure needs the form left open rather than cleared underneath. */
export function useSendFeedback() {
  return useMutation<FeedbackResponse, ApiError, FeedbackCreate>({
    mutationFn: async (body) => unwrap(await api.POST("/api/v1/feedback", { body })),
    onError: showApiError,
  })
}

/** Every feedback row (ratings and reports alike), admin only. */
export const adminFeedbackQuery = (params: AdminFeedbackListParams) =>
  queryOptions({
    queryKey: feedbackKeys.list(params),
    queryFn: async ({ signal }): Promise<FeedbackListResponse> =>
      unwrap(await api.GET("/api/v1/admin/feedback", { signal, params: { query: params } })),
  })

export function useAdminFeedback(params: AdminFeedbackListParams, opts?: ReadOptions) {
  return useQuery({ ...adminFeedbackQuery(params), placeholderData: keepPreviousData, ...opts })
}
