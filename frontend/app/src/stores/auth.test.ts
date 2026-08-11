import { describe, expect, it } from "vitest"
import { capabilities, mayWriteOwned } from "./auth"
import type { UserResponse } from "@/lib/api/client"

const asUser = (username: string) => ({ username }) as UserResponse

const ADMIN_PERMS = ["networks:manage_all", "runs:manage_all", "users:manage"]

describe("capabilities", () => {
  it("reads admin rights from the server's permission set, not the role name", () => {
    expect(capabilities("authenticated", { permissions: ADMIN_PERMS })).toEqual({
      isAdmin: true,
      canAdminister: true,
    })
  })

  it("gives a plain user neither flag", () => {
    const perms = ["networks:view", "networks:modify", "runs:view", "runs:modify"]
    expect(capabilities("authenticated", { permissions: perms })).toEqual({
      isAdmin: false,
      canAdminister: false,
    })
  })

  it("withholds isAdmin when manage_all covers only one resource", () => {
    expect(capabilities("authenticated", { permissions: ["networks:manage_all"] }).isAdmin).toBe(false)
  })

  it("treats single-user mode as owning everything, with no account to ask", () => {
    expect(capabilities("single-user", null)).toEqual({ isAdmin: true, canAdminister: false })
  })

  it("offers no admin surface to an anonymous visitor", () => {
    expect(capabilities("anonymous", null)).toEqual({ isAdmin: false, canAdminister: false })
  })
})

describe("mayWriteOwned", () => {
  it("allows the owner", () => {
    expect(mayWriteOwned("ada", { readOnly: false, isAdmin: false, user: asUser("ada") })).toBe(true)
  })

  it("refuses someone else's resource", () => {
    expect(mayWriteOwned("grace", { readOnly: false, isAdmin: false, user: asUser("ada") })).toBe(false)
  })

  it("allows an admin on someone else's resource", () => {
    expect(mayWriteOwned("grace", { readOnly: false, isAdmin: true, user: asUser("ada") })).toBe(true)
  })

  it("allows single-user mode, where there is no user to compare against", () => {
    expect(mayWriteOwned("system", { readOnly: false, isAdmin: true, user: null })).toBe(true)
  })

  it("refuses everything in read-only mode, owner and admin alike", () => {
    expect(mayWriteOwned("ada", { readOnly: true, isAdmin: false, user: asUser("ada") })).toBe(false)
    expect(mayWriteOwned("grace", { readOnly: true, isAdmin: true, user: asUser("ada") })).toBe(false)
    expect(mayWriteOwned("system", { readOnly: true, isAdmin: true, user: null })).toBe(false)
  })
})
