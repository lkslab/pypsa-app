import { describe, expect, it } from "vitest"
import { capabilities } from "./auth"

describe("capabilities", () => {
  it("gives an admin who may manage models both flags", () => {
    expect(capabilities("authenticated", { role: "admin" }, "admin_page")).toEqual({
      canAdminister: true,
      canConfigureModels: true,
    })
  })

  it("gives a plain member neither flag", () => {
    expect(capabilities("authenticated", { role: "member" }, null)).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("gives an auth-less session no admin surface, with no account to ask", () => {
    expect(capabilities("authenticated", null, null)).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("offers no admin surface to an anonymous visitor", () => {
    expect(capabilities("anonymous", null, null)).toEqual({
      canAdminister: false,
      canConfigureModels: false,
    })
  })

  it("lets anyone configure models when the settings dialog manages them", () => {
    expect(capabilities("authenticated", null, "settings_dialog").canConfigureModels).toBe(true)
  })
})
