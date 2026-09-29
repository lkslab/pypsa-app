/**
 * Turn ratings and general feedback: rate/clear a message's thumbs, submit a
 * report, and the admin listing over both. A rating updates the cached
 * message list optimistically and rolls back on failure, since a filled
 * thumb (not a toast) is the only confirmation shown.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  api,
  unwrap,
  unwrapVoid,
  type AgentMessageResponse,
  type ApiError,
  type FeedbackCreate,
  type FeedbackListResponse,
  type FeedbackResponse,
  type FeedbackTag,
} from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

export interface AdminFeedbackListParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  filter_q?: string
  after?: string
}

/** Writes `rating` onto one cached message, snapshotting the previous list for rollback. */
function writeRating(
  qc: ReturnType<typeof useQueryClient>,
  sessionId: string,
  messageId: string,
  rating: 1 | -1 | null,
): AgentMessageResponse[] | undefined {
  const previous = qc.getQueryData<AgentMessageResponse[]>(keys.agentMessages(sessionId))
  qc.setQueryData<AgentMessageResponse[]>(keys.agentMessages(sessionId), (old) =>
    old?.map((m) => (m.id === messageId ? { ...m, rating } : m)),
  )
  return previous
}

function restoreRating(
  qc: ReturnType<typeof useQueryClient>,
  sessionId: string,
  previous: AgentMessageResponse[] | undefined,
) {
  if (previous) qc.setQueryData(keys.agentMessages(sessionId), previous)
}

export function useRateMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation<
    FeedbackResponse,
    ApiError,
    { messageId: string; rating: 1 | -1; tags?: FeedbackTag[]; comment?: string },
    { previous: AgentMessageResponse[] | undefined }
  >({
    mutationFn: async ({ messageId, rating, tags, comment }) =>
      unwrap(
        await api.PUT("/api/v1/agent/sessions/{session_id}/messages/{message_id}/feedback", {
          params: { path: { session_id: sessionId, message_id: messageId } },
          body: { rating, tags: tags ?? [], comment: comment ?? null },
        }),
      ),
    onMutate: async ({ messageId, rating }) => {
      await qc.cancelQueries({ queryKey: keys.agentMessages(sessionId) })
      return { previous: writeRating(qc, sessionId, messageId, rating) }
    },
    onError: (error, _vars, context) => {
      restoreRating(qc, sessionId, context?.previous)
      showApiError(error)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
    },
  })
}

export function useClearRating(sessionId: string) {
  const qc = useQueryClient()
  return useMutation<
    void,
    ApiError,
    { messageId: string },
    { previous: AgentMessageResponse[] | undefined }
  >({
    mutationFn: async ({ messageId }) =>
      unwrapVoid(
        await api.DELETE("/api/v1/agent/sessions/{session_id}/messages/{message_id}/feedback", {
          params: { path: { session_id: sessionId, message_id: messageId } },
        }),
      ),
    onMutate: async ({ messageId }) => {
      await qc.cancelQueries({ queryKey: keys.agentMessages(sessionId) })
      return { previous: writeRating(qc, sessionId, messageId, null) }
    },
    onError: (error, _vars, context) => {
      restoreRating(qc, sessionId, context?.previous)
      showApiError(error)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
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
export function useAdminFeedback(params: AdminFeedbackListParams) {
  return useQuery<FeedbackListResponse>({
    queryKey: keys.adminFeedbackList(params),
    queryFn: async () => unwrap(await api.GET("/api/v1/admin/feedback", { params: { query: params } })),
    placeholderData: keepPreviousData,
  })
}
