import { beforeEach, describe, expect, it } from "vitest"
import { parseSessions, useActiveSessions } from "./sessions"

const store = () => useActiveSessions.getState()

describe("active chat session per project", () => {
  beforeEach(() => {
    useActiveSessions.setState({ activeSessions: {} })
  })

  it("remembers one session per project", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    store().setActiveSession("p1", "s9")
    expect(store().activeSessions).toEqual({ p1: "s9", p2: "s2" })
  })

  it("forgets the project's session on null", () => {
    store().setActiveSession("p1", "s1")
    store().setActiveSession("p2", "s2")
    store().setActiveSession("p1", null)
    expect(store().activeSessions).toEqual({ p2: "s2" })
  })

  it("forgetting an unknown project is a no-op", () => {
    store().setActiveSession("p1", "s1")
    const before = store().activeSessions
    store().setActiveSession("nope", null)
    expect(store().activeSessions).toBe(before)
  })
})

describe("persistence", () => {
  beforeEach(() => {
    useActiveSessions.setState(useActiveSessions.getInitialState())
    localStorage.clear()
  })

  it("writes only the sessions under its own key", () => {
    store().setActiveSession("p1", "s1")
    expect(JSON.parse(localStorage.getItem("pypsa-assistant-sessions")!).state).toEqual({
      activeSessions: { p1: "s1" },
    })
  })

  it("hydration keeps string ids", async () => {
    localStorage.setItem(
      "pypsa-assistant-sessions",
      JSON.stringify({ state: { activeSessions: { p1: "s1", p2: 7 } }, version: 0 }),
    )
    await useActiveSessions.persist.rehydrate()
    expect(store().activeSessions).toEqual({ p1: "s1" })
  })

  it("parseSessions drops a corrupt blob", () => {
    expect(parseSessions({ activeSessions: [1, 2] })).toEqual({ activeSessions: {} })
    expect(parseSessions(null)).toEqual({ activeSessions: {} })
  })
})
