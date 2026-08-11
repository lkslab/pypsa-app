import createClient, { type Middleware } from "openapi-fetch"
import type { components, paths } from "./schema"

export type Schemas = components["schemas"]
export type NetworkResponse = Schemas["NetworkResponse"]
export type NetworkListResponse = Schemas["NetworkListResponse"]
export type ComponentDataResponse = Schemas["ComponentDataResponse"]
export type TaskQueuedResponse = Schemas["TaskQueuedResponse"]
export type TaskStatusResponse = Schemas["TaskStatusResponse"]
export type UserResponse = Schemas["UserResponse"]
export type VersionResponse = Schemas["VersionResponse"]
export type ReportResponse = Schemas["ReportResponse"]
export type ReportCreate = Schemas["ReportCreate"]
export type ReportUpdate = Schemas["ReportUpdate"]
export type ReportContent = Schemas["ReportContent"]
export type RunSummary = Schemas["RunSummary"]
export type RunResponse = Schemas["RunResponse"]
export type RunCreate = Schemas["RunCreate"]
export type RunStatus = Schemas["RunStatus"]
export type RunListResponse = Schemas["RunListResponse"]
export type BackendPublicResponse = Schemas["BackendPublicResponse"]
export type BackendResponse = Schemas["BackendResponse"]
export type OutputFileResponse = Schemas["OutputFileResponse"]
export type AuthProviderInfo = Schemas["AuthProviderInfo"]
export type UserPublicResponse = Schemas["UserPublicResponse"]
export type Visibility = Schemas["Visibility"]
export type UserRole = Schemas["UserRole"]

export class ApiError extends Error {
  status: number
  detail: unknown

  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : `Request failed (${status})`)
    this.name = "ApiError"
    this.status = status
    this.detail = detail
  }

  get isDemoReadonly() {
    return this.status === 403 && typeof this.detail === "string" && /demo/i.test(this.detail)
  }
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
