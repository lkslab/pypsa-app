import createClient, { type Middleware } from "openapi-fetch"
import type { components, paths } from "./schema"

export type Schemas = components["schemas"]
export type NetworkEntry = Schemas["NetworkEntry"]
export type NetworkDetail = Schemas["NetworkDetail"]
export type ProjectNetworkListResponse = Schemas["ProjectNetworkListResponse"]
export type ComponentDataResponse = Schemas["ComponentDataResponse"]
export type TaskQueuedResponse = Schemas["TaskQueuedResponse"]
export type TaskStatusResponse = Schemas["TaskStatusResponse"]
export type UserResponse = Schemas["UserResponse"]
export type LoginRequest = Schemas["LoginRequest"]
export type RegisterRequest = Schemas["RegisterRequest"]
export type SetupRequest = Schemas["SetupRequest"]
export type VersionResponse = Schemas["VersionResponse"]
export type ReportResponse = Schemas["ReportResponse"]
export type ReportListItem = Schemas["ReportListItem"]
export type ReportCreate = Schemas["ReportCreate"]
export type ReportUpdate = Schemas["ReportUpdate"]
export type ReportOutputs = Schemas["ReportOutputs"]
export type ReportCellEntry = Schemas["ReportCellEntry"]
export type ReportRun = Schemas["ReportRun"]
export type RunSummary = Schemas["RunSummary"]
export type RunResponse = Schemas["RunResponse"]
export type RunCreate = Schemas["RunCreate"]
export type RunStatus = Schemas["RunStatus"]
export type AgentGalleryRow = Schemas["AgentGalleryRow"]
export type AgentGalleryVariant = Schemas["AgentGalleryVariant"]
export type RunListResponse = Schemas["RunListResponse"]
export type RunJobsResponse = Schemas["RunJobsResponse"]
export type RunJobFailure = Schemas["RunJobFailure"]
export type RunJob = Schemas["RunJobResponse"]
export type RuleAggregate = Schemas["RuleAggregate"]
export type BackendPublicResponse = Schemas["BackendPublicResponse"]
export type BackendResponse = Schemas["BackendResponse"]
export type TaskListItem = Schemas["TaskListItem"]
export type TaskListResponse = Schemas["TaskListResponse"]
export type ProjectResponse = Schemas["ProjectResponse"]
export type ProjectRole = Schemas["ProjectRole"]
export type ProjectListResponse = Schemas["ProjectListResponse"]
export type ProjectCreate = Schemas["ProjectCreate"]
export type ProjectUpdate = Schemas["ProjectUpdate"]
export type ProjectContentsResponse = Schemas["ProjectContentsResponse"]
export type ProjectRegisterRequest = Schemas["ProjectRegisterRequest"]
export type ProjectMemberResponse = Schemas["ProjectMemberResponse"]
export type ProjectMemberListResponse = Schemas["ProjectMemberListResponse"]
export type MemberLookupResponse = Schemas["MemberLookupResponse"]
export type UserPublicResponse = Schemas["UserPublicResponse"]
export type AdminProjectResponse = Schemas["AdminProjectResponse"]
export type AdminProjectListResponse = Schemas["AdminProjectListResponse"]
export type SharingCapabilities = Schemas["SharingCapabilities"]
export type DirectoryEntry = Schemas["DirectoryEntry"]
export type ConfigDeviation = Schemas["ConfigDeviation"]
export type ConfigDeviationsResponse = Schemas["ConfigDeviationsResponse"]
export type UserRole = Schemas["UserRole"]
export type UserCreate = Schemas["UserCreate"]
export type AgentSessionResponse = Schemas["AgentSessionResponse"]
export type MonitorResponse = Schemas["MonitorResponse"]
export type AgentSessionCreate = Schemas["AgentSessionCreate"]
export type AgentSessionAdminResponse = Schemas["AgentSessionAdminResponse"]
export type AgentSessionListResponse = Schemas["AgentSessionListResponse"]
export type AgentMessageResponse = Schemas["AgentMessageResponse"]
export type AgentMessageParts = Schemas["AgentMessageParts"]
export type TurnStartedResponse = Schemas["TurnStartedResponse"]
export type AgentLLMSettingsResponse = Schemas["AgentLLMSettingsResponse"]
export type AgentLLMSettingsUpdate = Schemas["AgentLLMSettingsUpdate"]
export type AgentConnectionTestRequest = Schemas["AgentConnectionTestRequest"]
export type AgentConnectionTestResult = Schemas["AgentConnectionTestResult"]
export type AgentModelEntry = Schemas["AgentModelEntry"]
export type AgentModelsResponse = Schemas["AgentModelsResponse"]
export type AgentModelUpdate = Schemas["AgentModelUpdate"]
export type MapGeoResponse = Schemas["MapGeoResponse"]
export type MapUnitGroup = Schemas["MapUnitGroup"]
export type MapConversion = Schemas["MapConversion"]
export type MapMetricsResponse = Schemas["MapMetricsResponse"]
export type MapBusMetrics = Schemas["MapBusMetrics"]
export type MapBranchMetrics = Schemas["MapBranchMetrics"]
export type MapFramesResponse = Schemas["MapFramesResponse"]
export type MapFrameSteps = Schemas["MapFrameSteps"]
export type MapHorizon = Schemas["MapHorizon"]
export type MapSnapshotsResponse = Schemas["MapSnapshotsResponse"]
export type MapSourcesResponse = Schemas["MapSourcesResponse"]
export type SourceEntry = Schemas["SourceEntry"]
export type SourceValuesResponse = Schemas["SourceValuesResponse"]
export type PlotBatchSpec = Schemas["PlotBatchSpec"]
export type PlotBatchResponse = Schemas["PlotBatchResponse"]
export type PlotRenderRequest = Schemas["PlotRenderRequest"]
export type PlotRender = Schemas["PlotRender"]
export type PlotRenderResponse = Schemas["PlotRenderResponse"]
export type PlotFrameDefaults = Schemas["PlotFrameDefaults"]
export type PlotKindInfo = Schemas["PlotKindInfo"]
export type PlotKindsResponse = Schemas["PlotKindsResponse"]
export type PlotParamFieldInfo = Schemas["PlotParamFieldInfo"]
export type FigureMetaResponse = Schemas["FigureMetaResponse"]
export type FigureListItemResponse = Schemas["FigureListItemResponse"]
export type ChartResponse = Schemas["ChartResponse"]
export type ChartSpec = Schemas["ChartSpec"]
export type ChartListItem = Schemas["ChartListItem"]
export type WorkflowStatusResponse = Schemas["WorkflowStatusResponse"]
export type RatingRequest = Schemas["RatingRequest"]
export type FeedbackContext = Schemas["FeedbackContext"]
export type FeedbackCreate = Schemas["FeedbackCreate"]
export type FeedbackResponse = Schemas["FeedbackResponse"]
export type FeedbackAdminResponse = Schemas["FeedbackAdminResponse"]
export type FeedbackListResponse = Schemas["FeedbackListResponse"]
/** The five reasons a thumbs-down rating may carry, the single source `RatingRequest.tags` already enumerates. */
export type FeedbackTag = RatingRequest["tags"][number]
/** A skill the user can invoke directly, the one list the API enumerates. */
export type SkillName = NonNullable<Schemas["AgentMessageCreate"]["skill"]>
export type MessagePart = NonNullable<AgentMessageParts["parts"]>[number]
export type ToolCallPart = Extract<MessagePart, { type: "tool-call" }>
export type RunRefPart = Extract<MessagePart, { type: "run-ref" }>
export type ReportRefPart = Extract<MessagePart, { type: "report-ref" }>
export type TaskRefPart = Extract<MessagePart, { type: "task-ref" }>
export type ChangeCardPart = Extract<MessagePart, { type: "change-card" }>
export type FigurePart = Extract<MessagePart, { type: "figure" }>
export type PlotPart = Extract<MessagePart, { type: "plot" }>
export type CustomFigurePart = Extract<MessagePart, { type: "custom-figure" }>
export type ChartPart = Extract<MessagePart, { type: "chart" }>

export class ApiError extends Error {
  status: number
  detail: unknown

  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : `Request failed (${status})`)
    this.name = "ApiError"
    this.status = status
    this.detail = detail
  }
}

/** Sentences for the statuses a user can do something about. */
const STATUS_MESSAGE: Record<number, string> = {
  401: "Your session has expired. Sign in again to continue.",
  403: "You do not have permission to do that.",
  404: "That is no longer there.",
  409: "Someone else changed this first. Reload to see the current version.",
  413: "That file is too large for this server.",
  429: "Too many requests. Wait a moment and try again.",
}

/**
 * A failure as a sentence. Server detail strings are usually the most specific
 * thing available and are kept, but a FastAPI 422 body is a JSON array of
 * {loc, msg, type} — readable to nobody — so those fall back to the status.
 */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = typeof error.detail === "string" ? error.detail : ""
    if (detail && !detail.trimStart().startsWith("[") && !detail.trimStart().startsWith("{")) {
      return detail
    }
    return STATUS_MESSAGE[error.status] ?? (error.status >= 500
      ? "The server had a problem. Try again in a moment."
      : "That request was not accepted.")
  }
  if (error instanceof Error) return error.message
  return String(error)
}

const authRedirect: Middleware = {
  async onResponse({ response, request }) {
    if (
      response.status === 401 &&
      !request.url.includes("/auth/") &&
      !window.location.pathname.startsWith("/login")
    ) {
      const next = encodeURIComponent(window.location.pathname + window.location.search)
      window.location.assign(`/login?next=${next}`)
    }
    return response
  },
}

export const api = createClient<paths>({
  baseUrl: "/",
  credentials: "include",
  // Look fetch up per call instead of capturing it when this module loads, so a
  // test can stand in for the network without reordering imports.
  fetch: (request) => globalThis.fetch(request),
})
api.use(authRedirect)

/**
 * Unwrap an openapi-fetch result, throwing a normalized ApiError on failure.
 * Every endpoint in the schema answers 2xx with a JSON body, so a missing body
 * is a broken response rather than a `T` — it throws instead of handing back
 * `undefined` wearing `T`'s type.
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    const err = result.error as { detail?: unknown } | undefined
    const detail = err?.detail ?? err ?? result.response.statusText
    throw new ApiError(result.response.status, typeof detail === "string" ? detail : JSON.stringify(detail))
  }
  if (result.data === undefined) {
    throw new ApiError(result.response.status, "Empty response body")
  }
  return result.data
}

/**
 * The same normalized error, for the 204 endpoints that answer with no body.
 * unwrap treats a missing body as broken, which is right for the JSON reads but
 * wrong here, so these calls check the status and return nothing.
 */
export function unwrapVoid(result: { error?: unknown; response: Response }): void {
  if (result.error !== undefined || !result.response.ok) {
    const err = result.error as { detail?: unknown } | undefined
    const detail = err?.detail ?? err ?? result.response.statusText
    throw new ApiError(result.response.status, typeof detail === "string" ? detail : JSON.stringify(detail))
  }
}
