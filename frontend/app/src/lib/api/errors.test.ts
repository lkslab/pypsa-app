/**
 * Every failed request reaches the user through errorMessage, so this is where
 * a raw FastAPI validation blob turns into a sentence instead of being toasted
 * verbatim.
 */
import { describe, expect, it } from "vitest"
import { ApiError, errorMessage, unwrap, unwrapVoid } from "./client"

function catchError(fn: () => unknown): unknown {
  try {
    fn()
  } catch (error) {
    return error
  }
  throw new Error("expected a throw")
}

describe("errorMessage", () => {
  it("keeps a server detail, which is the most specific thing available", () => {
    expect(errorMessage(new ApiError(400, "Workflow repository is not reachable"))).toBe(
      "Workflow repository is not reachable",
    )
  })

  it("does not show a FastAPI 422 body to the user", () => {
    const body = [{ loc: ["body", "workflow"], msg: "field required" }]
    const error = catchError(() =>
      unwrap({ error: body, response: new Response(null, { status: 422 }) }),
    )
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).detail).toBe("")
    expect((error as ApiError).code).toBeUndefined()
    expect(errorMessage(error)).toBe("That request was not accepted.")
  })

  it("keeps the code and body of a refusal", () => {
    const body = { detail: "Your account is pending approval", code: "account_pending" }
    const error = catchError(() => unwrap({ error: body, response: new Response(null, { status: 403 }) })) as ApiError
    expect(error.detail).toBe(body.detail)
    expect(error.code).toBe("account_pending")
    expect(error.body).toEqual(body)
  })

  it("keeps top-level extras such as the report on a 409", () => {
    const body = { detail: "This report changed since you opened it.", report: { id: "r1" } }
    const error = catchError(() => unwrapVoid({ error: body, response: new Response(null, { status: 409 }) })) as ApiError
    expect(error.body.report).toEqual({ id: "r1" })
    expect(error.code).toBeUndefined()
  })

  it("keeps the status text for a non-JSON body", () => {
    const response = new Response(null, { status: 502, statusText: "Bad Gateway" })
    const error = catchError(() => unwrap({ error: undefined, response: Object.defineProperty(response, "ok", { value: false }) })) as ApiError
    expect(error.detail).toBe("Bad Gateway")
    expect(error.body).toEqual({})
  })

  it("explains the statuses a user can act on", () => {
    expect(errorMessage(new ApiError(403, ""))).toMatch(/permission/i)
    expect(errorMessage(new ApiError(413, ""))).toMatch(/too large/i)
    expect(errorMessage(new ApiError(409, ""))).toMatch(/changed this first/i)
  })

  it("passes ordinary errors and strings through", () => {
    expect(errorMessage(new Error("network down"))).toBe("network down")
    expect(errorMessage("plain")).toBe("plain")
  })
})
