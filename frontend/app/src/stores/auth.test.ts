import { describe, expect, it } from "vitest"
import { capabilities } from "./auth"

describe("capabilities", () => {
  it("reads admin rights from the server's permission set, not the role name", () => {
    expect(
      capabilities("authenticated", {
        permissions: ["users:manage", "backends:manage", "system:manage", "projects:manage_all"],
      }),
    ).toEqual({
      isAdmin: true,
      canAdminister: true,
    })
  })

  it("gives a plain member neither flag", () => {
    expect(capabilities("authenticated", { permissions: [] })).toEqual({
      isAdmin: false,
      canAdminister: false,
    })
  })

  it("withholds isAdmin when only users:manage is held", () => {
    expect(capabilities("authenticated", { permissions: ["users:manage"] }).isAdmin).toBe(false)
  })

  it("withholds canAdminister when only projects:manage_all is held", () => {
    expect(capabilities("authenticated", { permissions: ["projects:manage_all"] }).canAdminister).toBe(
      false,
    )
  })

  it("treats single-user mode as owning everything, with no account to ask", () => {
    expect(capabilities("single-user", null)).toEqual({ isAdmin: true, canAdminister: false })
  })

  it("offers no admin surface to an anonymous visitor", () => {
    expect(capabilities("anonymous", null)).toEqual({ isAdmin: false, canAdminister: false })
  })
})
