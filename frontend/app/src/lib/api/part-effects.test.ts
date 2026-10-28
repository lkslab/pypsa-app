import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isTabOpen, isTabVisible, openTab, tabKey, useTabStore } from "@/stores/tabs"
import { useUnseenStore } from "@/stores/unseen"
import type { ChartRefPart } from "./client"
import { partEffects } from "./part-effects"
import { keys } from "./queries/keys"

const PATH = "results/networks/base.record"
const KEY = tabKey({ kind: "network", path: PATH })
const ref: ChartRefPart = {
  type: "chart-ref",
  project_id: "p1",
  scope_kind: "network",
  scope_id: PATH,
  entry_id: "e1",
  title: "Energy balance",
  gist: "Wind carries the winter.",
}

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

describe("partEffects", () => {
  it("stales the board and ledger and opens the network tab on its Results in an empty editor, flagging nothing", () => {
    const qc = new QueryClient()
    const spy = vi.spyOn(qc, "invalidateQueries")
    partEffects(ref, qc)
    expect(spy.mock.calls.map(([f]) => f?.queryKey)).toEqual([keys.board("p1", { kind: "network", id: PATH }), keys.ledger("p1", { kind: "network", id: PATH })])
    expect(isTabVisible(KEY)).toBe(true)
    expect(useUnseenStore.getState().keys[KEY]).toBeUndefined()
  })

  it("leaves a network tab on its Results unflagged", () => {
    openTab({ kind: "network", path: PATH }, { state: { section: "results" } })
    expect(isTabVisible(KEY)).toBe(true)
    partEffects(ref, new QueryClient())
    expect(useUnseenStore.getState().keys[KEY]).toBeUndefined()
  })

  it("flags the Results of a network tab on screen on its map", () => {
    openTab({ kind: "network", path: PATH })
    partEffects(ref, new QueryClient())
    expect(useUnseenStore.getState().keys[KEY]).toEqual({ results: true })
  })

  it("flags a network tab that is open but behind another", () => {
    openTab({ kind: "network", path: PATH })
    openTab({ kind: "network", path: "results/networks/other.record" })
    expect(isTabVisible(KEY)).toBe(false)
    partEffects(ref, new QueryClient())
    expect(useUnseenStore.getState().keys[KEY]).toEqual({ results: true })
    expect(isTabVisible(KEY)).toBe(false)
  })

  it("opens the network tab behind the active one and flags it", () => {
    openTab({ kind: "network", path: "results/networks/other.record" })
    partEffects(ref, new QueryClient())
    expect(isTabOpen(KEY)).toBe(true)
    expect(isTabVisible(KEY)).toBe(false)
    expect(useUnseenStore.getState().keys[KEY]).toEqual({ results: true })
  })

  it("does nothing for any other part", () => {
    const qc = new QueryClient()
    const spy = vi.spyOn(qc, "invalidateQueries")
    partEffects({ type: "text", text: "hi" }, qc)
    expect(spy).not.toHaveBeenCalled()
    expect(useUnseenStore.getState().keys).toEqual({})
    expect(isTabOpen(KEY)).toBe(false)
  })
})
