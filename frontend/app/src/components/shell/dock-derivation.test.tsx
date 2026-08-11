/**
 * The two derived dock readings. Both answer "what is this dock actually
 * showing", and both have to survive a stored choice the session has since
 * disabled — with no AuthProvider the tool context reads runsEnabled false,
 * which is exactly the case that matters.
 */
import { renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useDockStore, type Docks } from "@/stores/docks"
import { useDockVisible, useShownTool, useVisibleTools } from "./Dock"

const docks = (overrides: Partial<Docks>) =>
  useDockStore.setState((s) => ({ docks: { ...s.docks, ...overrides } }))

beforeEach(() => {
  useDockStore.setState({
    docks: {
      left: { tools: ["outline", "networks"], active: "networks", open: true },
      bottom: { tools: ["tasks", "runs"], active: "tasks", open: false },
      right: { tools: ["inspector", "assistant"], active: "inspector", open: false },
    },
  })
})

describe("useVisibleTools", () => {
  it("drops the tools the session disables", () => {
    const { result } = renderHook(() => useVisibleTools("bottom"))
    expect(result.current.map((t) => t.id)).toEqual(["tasks"])
  })

  it("keeps dock order", () => {
    const { result } = renderHook(() => useVisibleTools("left"))
    expect(result.current.map((t) => t.id)).toEqual(["outline", "networks"])
  })
})

describe("useShownTool", () => {
  it("is the stored tool when the session still allows it", () => {
    const { result } = renderHook(() => useShownTool("left"))
    expect(result.current?.id).toBe("networks")
  })

  it("falls back to the first visible tool when the stored one is disabled", () => {
    docks({ bottom: { tools: ["tasks", "runs"], active: "runs", open: true } })
    const { result } = renderHook(() => useShownTool("bottom"))
    expect(result.current?.id).toBe("tasks")
  })

  it("does not write the fallback back to the store", () => {
    docks({ bottom: { tools: ["tasks", "runs"], active: "runs", open: true } })
    renderHook(() => useShownTool("bottom"))
    // The stored choice survives, so re-enabling runs restores it rather than
    // leaving the dock stuck on whatever it fell back to.
    expect(useDockStore.getState().docks.bottom.active).toBe("runs")
  })

  it("is undefined when every tool in the dock is disabled", () => {
    docks({ bottom: { tools: ["runs"], active: "runs", open: true } })
    const { result } = renderHook(() => useShownTool("bottom"))
    expect(result.current).toBeUndefined()
  })
})

describe("useDockVisible", () => {
  it("is false while the dock is closed", () => {
    const { result } = renderHook(() => useDockVisible("bottom"))
    expect(result.current).toBe(false)
  })

  it("is true for an open dock with something to show", () => {
    docks({ bottom: { tools: ["tasks", "runs"], active: "tasks", open: true } })
    const { result } = renderHook(() => useDockVisible("bottom"))
    expect(result.current).toBe(true)
  })

  it("is false for an open dock whose tools are all disabled", () => {
    docks({ bottom: { tools: ["runs"], active: "runs", open: true } })
    const { result } = renderHook(() => useDockVisible("bottom"))
    expect(result.current).toBe(false)
  })
})
