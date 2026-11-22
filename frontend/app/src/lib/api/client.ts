import createClient, { type Middleware } from "openapi-fetch"
import type { Readable } from "openapi-typescript-helpers"
import { ApiError } from "./errors"
import type { paths } from "./schema"

/** Send an expired session to the login page, back to where it was. */
export function redirectOnUnauthorized(response: Response, url: string) {
  if (
    response.status === 401 &&
    !url.includes("/auth/") &&
    !window.location.pathname.startsWith("/login")
  ) {
    const next = encodeURIComponent(window.location.pathname + window.location.search)
    window.location.assign(`/login?next=${next}`)
  }
}

const authRedirect: Middleware = {
  async onResponse({ response, request }) {
    redirectOnUnauthorized(response, request.url)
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

/** An ApiError from a failed result: an object body is kept whole, its string `detail` becomes the message. */
function toApiError(result: { error?: unknown; response: Response }): ApiError {
  const { error, response } = result
  if (typeof error === "object" && error !== null) {
    const body = error as Record<string, unknown>
    return new ApiError(response.status, typeof body.detail === "string" ? body.detail : "", body)
  }
  return new ApiError(
    response.status,
    typeof error === "string" && error ? error : response.statusText,
  )
}

/**
 * Unwrap an openapi-fetch result, throwing a normalized ApiError on failure.
 * Every endpoint in the schema answers 2xx with a JSON body, so a missing body
 * is a broken response rather than a `T` — it throws instead of handing back
 * `undefined` wearing `T`'s type.
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) throw toApiError(result)
  if (result.data === undefined) {
    throw new ApiError(result.response.status, "Empty response body")
  }
  return result.data
}

/**
 * `unwrap` for a response with fixed-length tuples, which openapi-fetch's `Readable` flattens to `number[]`.
 */
export function unwrapSchema<T>(result: {
  data?: Readable<T>
  error?: unknown
  response: Response
}): T {
  return unwrap(result) as T
}

/**
 * The same normalized error, for the 204 endpoints that answer with no body.
 * unwrap treats a missing body as broken, which is right for the JSON reads but
 * wrong here, so these calls check the status and return nothing.
 */
export function unwrapVoid(result: { error?: unknown; response: Response }): void {
  if (result.error !== undefined || !result.response.ok) throw toApiError(result)
}
