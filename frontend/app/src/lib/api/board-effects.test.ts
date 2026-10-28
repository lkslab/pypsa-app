import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { focusedGroup, isTabOpen, isTabVisible, openTab, tabKey, useTabStore } from "@/stores/tabs"
import { useUnseenStore } from "@/stores/unseen"
import { boardEffects } from "./board-effects"
import { keys } from "./queries/keys"

const PATH = "results/networks/base.record"
const NETWORK = { kind: "network" as const, id: PATH }
const NETWORK_KEY = tabKey({ kind: "network", path: PATH })
const PLANNED = { kind: "planned" as const, id: "s1" }
const PLANNED_KEY = tabKey({ kind: "planned", sessionId: "s1" })

const entries = () => focusedGroup(useTabStore.getState()).entries

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

describe("boardEffects", () => {
  it("stales the board and its ledger", () => {
    const qc = new QueryClient()
    const spy = vi.spyOn(qc, "invalidateQueries")
    boardEffects("p1", NETWORK, qc)
    expect(spy.mock.calls.map(([f]) => f?.queryKey)).toEqual([keys.board("p1", NETWORK), keys.ledger("p1", NETWORK)])
  })

  it("opens the tab active on its Results section in an empty editor and flags nothing", () => {
    boardEffects("p1", NETWORK, new QueryClient())
    expect(isTabVisible(NETWORK_KEY)).toBe(true)
    expect(entries()[0].state).toEqual({ section: "results" })
    expect(useUnseenStore.getState().keys).toEqual({})
  })

  it("opens the tab behind the active one, on its Inputs, and flags it", () => {
    openTab({ kind: "network", path: PATH })
    boardEffects("p1", { kind: "run", id: "r1" }, new QueryClient())
    expect(isTabVisible(NETWORK_KEY)).toBe(true)
    expect(entries().map((e) => e.key)).toEqual([NETWORK_KEY, "run:r1"])
    expect(entries()[1].state).toEqual({ section: "inputs" })
    expect(useUnseenStore.getState().keys["run:r1"]).toEqual({ inputs: true })
  })

  it("flags the Results of a network tab that is on screen but on its map", () => {
    openTab({ kind: "network", path: PATH })
    expect(isTabVisible(NETWORK_KEY)).toBe(true)
    boardEffects("p1", NETWORK, new QueryClient())
    expect(entries()).toHaveLength(1)
    expect(useUnseenStore.getState().keys[NETWORK_KEY]).toEqual({ results: true })
  })

  it("opens a run's comparisons on the run tab's Results and flags that section", () => {
    openTab({ kind: "network", path: PATH })
    boardEffects("p1", { kind: "compare", id: "r1" }, new QueryClient())
    expect(entries()[1].state).toEqual({ section: "results" })
    expect(useUnseenStore.getState().keys["run:r1"]).toEqual({ results: true })
  })

  it("flags an open hidden tab without re-activating it", () => {
    openTab({ kind: "planned", sessionId: "s1" })
    openTab({ kind: "network", path: PATH })
    boardEffects("p1", PLANNED, new QueryClient())
    expect(isTabVisible(NETWORK_KEY)).toBe(true)
    expect(entries()).toHaveLength(2)
    expect(useUnseenStore.getState().keys[PLANNED_KEY]).toEqual({ inputs: true })
  })

  it("opens nothing for another project but still flags the key", () => {
    boardEffects("p2", NETWORK, new QueryClient())
    expect(isTabOpen(NETWORK_KEY)).toBe(false)
    expect(useUnseenStore.getState().keys[NETWORK_KEY]).toEqual({ results: true })
  })

  it("seeds a planned run's tab with no section, it has the one", () => {
    openTab({ kind: "network", path: PATH })
    boardEffects("p1", PLANNED, new QueryClient())
    expect(entries()[1].state).toEqual({})
  })

  it("is idempotent for the ref tier, which reports once as an event and once as a part", () => {
    openTab({ kind: "network", path: "results/networks/other.record" })
    boardEffects("p1", NETWORK, new QueryClient())
    boardEffects("p1", NETWORK, new QueryClient())
    expect(entries()).toHaveLength(2)
    expect(useUnseenStore.getState().keys[NETWORK_KEY]).toEqual({ results: true })
  })
})
