/**
 * The frame (chat, sizes, mobile view) lives on the tab store. The chat intents
 * route by viewport, the non-persisted mobile view below md and the persisted
 * desktop panel above, so no caller can write the desktop preference on mobile.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { DEFAULT_FRAME, parseFrame } from "./frame"
import { openTab, showChat, toggleChat, useTabStore } from "."

const setWidth = (width: number) =>
  Object.defineProperty(window, "innerWidth", { value: width, writable: true, configurable: true })

const frame = () => useTabStore.getState().frame

beforeEach(() => {
  localStorage.clear()
  useTabStore.setState({
    projects: {},
    activeProjectId: "p1",
    frame: { ...DEFAULT_FRAME, chat: false },
  })
})

afterEach(() => setWidth(1024))

describe("on a desktop viewport", () => {
  beforeEach(() => setWidth(1024))

  it("showChat opens the panel and leaves the mobile view alone", () => {
    showChat()
    expect(frame().chat).toBe(true)
    expect(frame().mobileView).toBe("editor")
  })

  it("toggleChat flips chat and leaves mobileView", () => {
    toggleChat()
    expect(frame().chat).toBe(true)
    toggleChat()
    expect(frame().chat).toBe(false)
    expect(frame().mobileView).toBe("editor")
  })
})

describe("on a mobile viewport", () => {
  beforeEach(() => setWidth(500))

  it("showChat brings the mobile chat forward and leaves chat", () => {
    showChat()
    expect(frame().mobileView).toBe("chat")
    expect(frame().chat).toBe(false)
  })

  it("toggleChat flips mobileView and leaves chat", () => {
    toggleChat()
    expect(frame().mobileView).toBe("chat")
    toggleChat()
    expect(frame().mobileView).toBe("editor")
    expect(frame().chat).toBe(false)
  })

  it("openTab brings the editor forward", () => {
    showChat()
    openTab({ kind: "run", runId: "r1", projectId: "p1" })
    expect(frame().mobileView).toBe("editor")
  })
})

describe("sizes", () => {
  it("round-trip per surface", () => {
    useTabStore.getState().setSizes("shell", [20, 80])
    useTabStore.getState().setSizes("editor", [50, 50])
    useTabStore.getState().setSizes("shell", [30, 70])
    expect(frame().sizes).toEqual({ shell: [30, 70], editor: [50, 50] })
  })
})

describe("persistence", () => {
  const rehydrateWith = async (payload: unknown) => {
    useTabStore.setState({ frame: { ...DEFAULT_FRAME } })
    localStorage.setItem("pypsa-workspace", JSON.stringify(payload))
    await useTabStore.persist.rehydrate()
  }

  it("writes chat and sizes, never mobileView", () => {
    useTabStore.getState().toggleChat()
    useTabStore.getState().setSizes("shell", [25, 75])
    const written = JSON.parse(localStorage.getItem("pypsa-workspace")!)
    expect(written.state.frame).toEqual({ chat: true, sizes: { shell: [25, 75] } })
  })

  it("keeps chat and sizes and defaults mobileView", async () => {
    await rehydrateWith({
      state: { frame: { chat: false, sizes: { shell: [25, 75] }, mobileView: "chat" } },
      version: 0,
    })
    expect(frame()).toEqual({ chat: false, sizes: { shell: [25, 75] }, mobileView: "editor" })
  })

  it("drops junk", async () => {
    await rehydrateWith({ state: { frame: { chat: 0, sizes: null } }, version: 0 })
    expect(frame()).toEqual(DEFAULT_FRAME)
    expect(parseFrame("junk")).toEqual({ chat: DEFAULT_FRAME.chat, sizes: {} })
  })
})
