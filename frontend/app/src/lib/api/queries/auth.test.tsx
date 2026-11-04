/**
 * The signed-in user read: /auth/me answers 200 (a user), 401 or 403 (no
 * session, null), and anything else is an error rather than an answer.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ME, VERSION, renderAppHook, stubFetch } from "@/test/query-harness"
import { useMe } from "./auth"

/** The provider's own `/auth/me` read answers `body`; `useMe` shares its cache entry. */
function renderMe(body: unknown, status = 200) {
  const stub = stubFetch()
  stub.route("/api/v1/version/", VERSION)
  stub.route("/api/v1/auth/me", body, status)
  return renderAppHook(() => useMe({ throwOnError: false }), { stub })
}

describe("useMe", () => {
  it("returns the user on a 200", async () => {
    const { result } = renderMe(ME)
    await waitFor(() => expect(result.current.data).toEqual(ME))
  })

  it.each([
    [401, { detail: "Not signed in" }],
    [403, { detail: "Your account is pending approval", code: "account_pending" }],
  ])("treats a %i as no signed-in user", async (status, body) => {
    const { result } = renderMe(body, status)
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toBeNull()
  })

  it("surfaces a 500 as an error", async () => {
    const { result } = renderMe({ detail: "boom" }, 500)
    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})
