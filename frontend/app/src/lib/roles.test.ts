import { describe, expect, it } from "vitest"
import { canEdit, canOwn, ROLE_LABEL } from "./roles"

describe("canEdit", () => {
  it("allows an owner", () => {
    expect(canEdit("owner")).toBe(true)
  })

  it("allows an editor", () => {
    expect(canEdit("editor")).toBe(true)
  })

  it("refuses a viewer", () => {
    expect(canEdit("viewer")).toBe(false)
  })
})

describe("canOwn", () => {
  it("allows only an owner", () => {
    expect(canOwn("owner")).toBe(true)
    expect(canOwn("editor")).toBe(false)
    expect(canOwn("viewer")).toBe(false)
  })
})

describe("ROLE_LABEL", () => {
  it("names every role", () => {
    expect(ROLE_LABEL.owner).toBe("Owner")
    expect(ROLE_LABEL.editor).toBe("Editor")
    expect(ROLE_LABEL.viewer).toBe("Viewer")
  })
})
