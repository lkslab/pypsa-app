import { describe, expect, it } from "vitest"
import { capabilities } from "./auth"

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
