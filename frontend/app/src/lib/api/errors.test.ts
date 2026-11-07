/**
 * Every failed request reaches the user through ApiError.message, so this is
 * where a raw FastAPI validation blob turns into a sentence instead of being
 * toasted verbatim.
 */
import { describe, expect, it } from "vitest"
import { unwrap, unwrapVoid } from "./client"
import { ApiError, isNotFound } from "./errors"

function catchError(fn: () => unknown): unknown {
  try {
    fn()
  } catch (error) {
    return error
  }
  throw new Error("expected a throw")
}

describe("ApiError", () => {
  it("keeps a server detail, which is the most specific thing available", () => {
    expect(new ApiError(400, "Workflow repository is not reachable").message).toBe(
      "Workflow repository is not reachable",
    )
  })

  it("does not show a FastAPI 422 body to the user", () => {
    const body = { detail: [{ loc: ["body", "workflow"], msg: "field required" }] }
    const error = catchError(() =>
      unwrap({ error: body, response: new Response(null, { status: 422 }) }),
    )
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).detail).toBe("")
    expect((error as ApiError).code).toBeUndefined()
    expect((error as ApiError).message).toBe("That request was not accepted.")
  })

  it("keeps the code and body of a refusal", () => {
    const body = { detail: "Your account is pending approval", code: "account_pending" }
    const error = catchError(() =>
      unwrap({ error: body, response: new Response(null, { status: 403 }) }),
    ) as ApiError
    expect(error.detail).toBe(body.detail)
    expect(error.code).toBe("account_pending")
    expect(error.body).toEqual(body)
  })

  it("keeps top-level extras such as the report on a 409", () => {
    const body = { detail: "This report changed since you opened it.", report: { id: "r1" } }
    const error = catchError(() =>
      unwrapVoid({ error: body, response: new Response(null, { status: 409 }) }),
    ) as ApiError
    expect(error.body.report).toEqual({ id: "r1" })
    expect(error.code).toBeUndefined()
  })

  it("keeps the status text for a non-JSON body", () => {
    const response = new Response(null, { status: 502, statusText: "Bad Gateway" })
    const error = catchError(() => unwrap({ error: undefined, response })) as ApiError
    expect(error.detail).toBe("Bad Gateway")
    expect(error.body).toEqual({})
  })

  it("explains the statuses a user can act on", () => {
    expect(new ApiError(403, "").message).toMatch(/permission/i)
    expect(new ApiError(413, "").message).toMatch(/too large/i)
    expect(new ApiError(409, "").message).toMatch(/changed this first/i)
  })

  it("falls back to a generic sentence when the status has no entry", () => {
    expect(new ApiError(503, "").message).toBe("The server had a problem. Try again in a moment.")
    expect(new ApiError(418, "").message).toBe("That request was not accepted.")
  })

  it("prefers the detail over the status table", () => {
    expect(new ApiError(403, "Your account is pending approval").message).toBe(
      "Your account is pending approval",
    )
  })
})

describe("isNotFound", () => {
  it("is true only for a 404 ApiError", () => {
    expect(isNotFound(new ApiError(404, ""))).toBe(true)
    expect(isNotFound(new ApiError(403, ""))).toBe(false)
    expect(isNotFound(new Error("404"))).toBe(false)
    expect(isNotFound(undefined)).toBe(false)
  })
})
