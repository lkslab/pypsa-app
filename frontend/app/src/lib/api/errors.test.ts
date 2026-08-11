/**
 * Every failed request reaches the user through errorMessage, so this is where
 * a raw FastAPI validation blob turns into a sentence instead of being toasted
 * verbatim.
 */
import { describe, expect, it } from "vitest"
import { ApiError, errorMessage } from "./client"

describe("errorMessage", () => {
  it("keeps a server detail, which is the most specific thing available", () => {
    expect(errorMessage(new ApiError(400, "Workflow repository is not reachable"))).toBe(
      "Workflow repository is not reachable",
    )
  })

  it("does not show a FastAPI 422 body to the user", () => {
    const detail = JSON.stringify([{ loc: ["body", "workflow"], msg: "field required" }])
    const message = errorMessage(new ApiError(422, detail))
    expect(message).not.toContain("loc")
    expect(message).toBe("That request was not accepted.")
  })

  it("does not show a serialized object either", () => {
    expect(errorMessage(new ApiError(500, JSON.stringify({ trace: "…" })))).toBe(
      "The server had a problem. Try again in a moment.",
    )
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
