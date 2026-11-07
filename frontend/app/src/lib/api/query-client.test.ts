import { describe, expect, it } from "vitest"
import { ApiError } from "./errors"
import { queryClientOptions } from "./query-client"

const retry = queryClientOptions.defaultOptions!.queries!.retry as (
  count: number,
  error: Error,
) => boolean

describe("default retry", () => {
  it("never retries a 4xx", () => {
    for (const status of [400, 401, 403, 404, 422, 429]) {
      expect(retry(0, new ApiError(status, ""))).toBe(false)
    }
  })

  it("retries a 5xx once", () => {
    expect(retry(0, new ApiError(500, ""))).toBe(true)
    expect(retry(1, new ApiError(503, ""))).toBe(false)
  })

  it("retries a network failure once", () => {
    expect(retry(0, new TypeError("Failed to fetch"))).toBe(true)
    expect(retry(1, new TypeError("Failed to fetch"))).toBe(false)
  })
})
