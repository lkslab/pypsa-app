import { act, renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { boardScopeKey, requestBoardFocus, useConsumeBoardFocus } from "./focus"

// The store is module-level and outlives each test, so every test takes its own scope.
describe("board focus", () => {
  it("keys a scope by kind and id", () => {
    expect(boardScopeKey("run", "r1")).toBe("run:r1")
  })

  it("hands a request to its scope only", () => {
    act(() => requestBoardFocus("run:only", "e1"))
    const mine = renderHook(() => useConsumeBoardFocus("run:only"))
    const other = renderHook(() => useConsumeBoardFocus("run:elsewhere"))
    expect(mine.result.current.entryId).toBe("e1")
    expect(other.result.current.entryId).toBeUndefined()
  })

  it("clears the entry on consume", () => {
    act(() => requestBoardFocus("run:consume", "e1"))
    const { result } = renderHook(() => useConsumeBoardFocus("run:consume"))
    act(() => result.current.consume())
    expect(result.current.entryId).toBeUndefined()
  })

  it("replaces an earlier request on the same scope", () => {
    act(() => requestBoardFocus("run:replace", "e1"))
    act(() => requestBoardFocus("run:replace", "e2"))
    const { result } = renderHook(() => useConsumeBoardFocus("run:replace"))
    expect(result.current.entryId).toBe("e2")
  })

  it("leaves a newer request in place when a stale consume lands", () => {
    act(() => requestBoardFocus("run:stale", "a"))
    const { result } = renderHook(() => useConsumeBoardFocus("run:stale"))
    const staleConsume = result.current.consume
    act(() => requestBoardFocus("run:stale", "b"))
    act(() => staleConsume())
    expect(result.current.entryId).toBe("b")
  })

  it("does nothing when consume runs with nothing pending", () => {
    const { result } = renderHook(() => useConsumeBoardFocus("run:empty"))
    act(() => result.current.consume())
    expect(result.current.entryId).toBeUndefined()
  })
})
