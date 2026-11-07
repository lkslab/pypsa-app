/**
 * useMemberLookup: fires only past two characters, trims the search it keys and
 * sends, and a caller's `enabled` can narrow the read but never widen it.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { apiRequests, renderAppHook, stubFetch } from "@/test/query-harness"
import { projectKeys, useMemberLookup } from "./projects"

const LOOKUP = "/api/v1/projects/p1/members/lookup"

describe("useMemberLookup", () => {
  it("does not fetch a one-character search", async () => {
    const stub = stubFetch()
    const { result } = renderAppHook(() => useMemberLookup("p1", " a "), { stub })
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(result.current.fetchStatus).toBe("idle")
    expect(apiRequests(stub)).toHaveLength(0)
  })

  it("fetches the trimmed search under the member list's prefix", async () => {
    const stub = stubFetch()
    stub.route(LOOKUP, { data: [] })
    const { result, client } = renderAppHook(() => useMemberLookup("p1", " al "), { stub })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(new URL(apiRequests(stub)[0].url).searchParams.get("q")).toBe("al")
    expect(client.getQueryData(projectKeys.memberLookup("p1", "al"))).toEqual({ data: [] })
  })

  it("stays idle when the caller disables it", async () => {
    const stub = stubFetch()
    const { result } = renderAppHook(() => useMemberLookup("p1", "alice", { enabled: false }), {
      stub,
    })
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(result.current.fetchStatus).toBe("idle")
    expect(apiRequests(stub)).toHaveLength(0)
  })
})
