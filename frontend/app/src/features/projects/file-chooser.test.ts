import { beforeEach, describe, expect, it } from "vitest"
import { useFileChooserStore } from "./file-chooser"

describe("file chooser store", () => {
  beforeEach(() => {
    useFileChooserStore.setState({ lastDir: undefined })
    localStorage.clear()
  })

  it("fresh store has undefined lastDir", () => {
    expect(useFileChooserStore.getState().lastDir).toBeUndefined()
  })

  it("setLastDir persists under the key", () => {
    useFileChooserStore.getState().setLastDir("/home/user/projects")
    expect(useFileChooserStore.getState().lastDir).toBe("/home/user/projects")

    const stored = JSON.parse(localStorage.getItem("pypsa-file-chooser")!)
    expect(stored.state).toEqual({ lastDir: "/home/user/projects" })
  })
})
