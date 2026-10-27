import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { capabilities, fetchMe } from "./auth"

describe("fetchMe", () => {
  let http: FetchStub
  beforeEach(() => {
    http = stubFetch()
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    [401, { detail: "Not signed in" }],
    [403, { detail: "Your account is pending approval", code: "account_pending" }],
  ])("treats a %i from /auth/me as no signed-in user", async (status, body) => {
    http.route("/api/v1/auth/me", body, status)
    expect(await fetchMe()).toEqual({ mode: "anonymous", user: null })
  })
})

describe("capabilities", () => {
  it("gives an admin in authenticated server mode all three flags", () => {
    expect(capabilities("authenticated", { role: "admin" }, "server")).toEqual({
      isAdmin: true,
      canAdminister: true,
      canConfigureModels: true,
    })
  })

  it("gives a plain member no flag", () => {
    expect(capabilities("authenticated", { role: "member" }, "server")).toEqual({
      isAdmin: false,
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("treats single-user mode as owning everything, with no account to ask", () => {
    expect(capabilities("single-user", null, "server")).toEqual({
      isAdmin: true,
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("offers no admin surface to an anonymous visitor", () => {
    expect(capabilities("anonymous", null, "server")).toEqual({
      isAdmin: false,
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("lets anyone configure models on a local install", () => {
    expect(capabilities("single-user", null, "local").canConfigureModels).toBe(true)
  })
})
