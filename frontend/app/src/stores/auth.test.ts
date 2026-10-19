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
  it("reads admin rights from the server's permission set, not the role name", () => {
    expect(
      capabilities("authenticated", {
        permissions: ["users:manage", "backends:manage", "system:manage", "projects:manage_all"],
      }, "server"),
    ).toEqual({
      isAdmin: true,
      canAdminister: true,
      canConfigureModels: true,
    })
  })

  it("gives a plain member neither flag", () => {
    expect(capabilities("authenticated", { permissions: [] }, "server")).toEqual({
      isAdmin: false,
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("withholds isAdmin when only users:manage is held", () => {
    expect(capabilities("authenticated", { permissions: ["users:manage"] }, "server").isAdmin).toBe(false)
  })

  it("withholds canAdminister when only projects:manage_all is held", () => {
    expect(capabilities("authenticated", { permissions: ["projects:manage_all"] }, "server").canAdminister).toBe(
      false,
    )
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

  it("gates model configuration on system:manage, not users:manage", () => {
    expect(capabilities("authenticated", { permissions: ["system:manage"] }, "server").canConfigureModels).toBe(
      true,
    )
    expect(capabilities("authenticated", { permissions: ["users:manage"] }, "server").canConfigureModels).toBe(
      false,
    )
  })

  it("lets anyone configure models on a local install", () => {
    expect(capabilities("single-user", null, "local").canConfigureModels).toBe(true)
  })
})
