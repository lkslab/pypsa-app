/**
 * The non-hook chat intents route by viewport, the non-persisted mobile view
 * below md and the persisted desktop panel above, so no caller can write the
 * desktop preference on mobile.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { openTab, useTabStore } from "@/workspace"
import { useMobileView } from "./mobile-view"
import { showChat, toggleChat, useWorkspaceLayout } from "./workspace-layout"

const setWidth = (width: number) =>
  Object.defineProperty(window, "innerWidth", { value: width, writable: true, configurable: true })

beforeEach(() => {
  useMobileView.setState({ view: "editor" })
  useWorkspaceLayout.setState({ chat: false })
})

afterEach(() => setWidth(1024))

describe("on a desktop viewport", () => {
  beforeEach(() => setWidth(1024))

  it("showChat opens the persisted panel and leaves the mobile view alone", () => {
    showChat()

    expect(useWorkspaceLayout.getState().chat).toBe(true)
    expect(useMobileView.getState().view).toBe("editor")
  })

  it("toggleChat flips the persisted panel", () => {
    toggleChat()
    expect(useWorkspaceLayout.getState().chat).toBe(true)

    toggleChat()
    expect(useWorkspaceLayout.getState().chat).toBe(false)
    expect(useMobileView.getState().view).toBe("editor")
  })
})

describe("on a mobile viewport", () => {
  beforeEach(() => setWidth(500))

  it("showChat brings the mobile chat forward and never writes the preference", () => {
    showChat()

    expect(useMobileView.getState().view).toBe("chat")
    expect(useWorkspaceLayout.getState().chat).toBe(false)
  })

  it("toggleChat swaps the mobile view and never writes the preference", () => {
    toggleChat()
    expect(useMobileView.getState().view).toBe("chat")

    toggleChat()
    expect(useMobileView.getState().view).toBe("editor")
    expect(useWorkspaceLayout.getState().chat).toBe(false)
  })
})

describe("opening a tab on a mobile viewport", () => {
  beforeEach(() => {
    setWidth(500)
    useMobileView.setState({ view: "chat" })
    useTabStore.setState({ projects: {}, activeProjectId: null })
    useTabStore.getState().setActiveProject("p1")
  })

  it("openTab brings the editor forward", () => {
    openTab({ kind: "network", path: "n1" })

    expect(useMobileView.getState().view).toBe("editor")
  })

  it("the store's open alone leaves the view alone", () => {
    useTabStore.getState().open({ kind: "network", path: "n1" })

    expect(useMobileView.getState().view).toBe("chat")
  })
})
