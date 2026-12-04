import createClient from "openapi-fetch"
import type { components, paths } from "./schema"

export type Schemas = components["schemas"]
export type SessionRow = Schemas["SessionRow"]
export type Turn = Schemas["Turn"]
export type TurnUsage = Schemas["TurnUsage"]
export type SpanNode = Schemas["SpanNode"]
export type SpanDetail = Schemas["SpanDetail"]
export type PromptDocument = Schemas["PromptDocument"]
export type PromptDiff = Schemas["PromptDiff"]
export type Persona = Schemas["Persona"]
export type ModelsResponse = Schemas["ModelsResponse"]
export type SessionArtifact = Schemas["SessionArtifact"]
export type SessionRun = Schemas["SessionRun"]
export type SessionFigure = Schemas["SessionFigure"]
export type StudySnapshot = Schemas["StudySnapshot"]
export type ArtifactsView = Schemas["ArtifactsView"]
export type NewSessionRequest = Schemas["NewSessionRequest"]
export type ComposeRequest = Schemas["ComposeRequest"]
export type SimReplyRequest = Schemas["SimReplyRequest"]
export type Trigger = Schemas["Trigger"]
export type TriggerIn = Schemas["TriggerIn"]
export type BatchRow = Schemas["BatchRow"]
export type Settings = Schemas["Settings"]
export type SettingsOut = Schemas["SettingsOut"]
export type ModelPrice = Schemas["ModelPrice"]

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

export const api = createClient<paths>({
  baseUrl: "/",
  // Look fetch up per call instead of capturing it when this module loads, so a
  // test can stand in for the network without reordering imports.
  fetch: (request) => globalThis.fetch(request),
})

/**
 * Unwrap an openapi-fetch result, throwing a normalized ApiError on failure.
 * Every endpoint in the schema answers 2xx with a JSON body, so a missing body
 * is a broken response rather than a `T` - it throws instead of handing back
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
