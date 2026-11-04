import { describe, expect, it } from "vitest"
import { capabilities } from "./auth"

describe("capabilities", () => {
  it("gives an admin in authenticated server mode both flags", () => {
    expect(capabilities("authenticated", { role: "admin" }, "server")).toEqual({
      canAdminister: true,
      canConfigureModels: true,
    })
  })

  it("gives a plain member neither flag", () => {
    expect(capabilities("authenticated", { role: "member" }, "server")).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("gives single-user mode no admin surface, with no account to ask", () => {
    expect(capabilities("single-user", null, "server")).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("offers no admin surface to an anonymous visitor", () => {
    expect(capabilities("anonymous", null, "server")).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("lets anyone configure models on a local install", () => {
    expect(capabilities("single-user", null, "local").canConfigureModels).toBe(true)
  })
})
