import { beforeEach, describe, expect, it } from "vitest"
import { clearUnseen, isUnseenKey, markUnseen, noteBoard, useUnseenStore } from "./unseen"

const KEY = "network:results/networks/base.record"

beforeEach(() => {
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

describe("unseen", () => {
  it("marks and clears a key", () => {
    markUnseen(KEY)
    expect(isUnseenKey(KEY)).toBe(true)
    clearUnseen(KEY)
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("takes a board's first data as the baseline without marking", () => {
    noteBoard(KEY, ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
    expect(useUnseenStore.getState().baseline[KEY]).toEqual(["e1", "e2"])
  })

  it("marks the key when an entry appears while the tab is hidden", () => {
    noteBoard(KEY, ["e1"], false)
    noteBoard(KEY, ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(true)
    expect(useUnseenStore.getState().baseline[KEY]).toEqual(["e1", "e2"])
  })

  it("does not mark while the tab is visible, but moves the baseline on", () => {
    noteBoard(KEY, ["e1"], false)
    noteBoard(KEY, ["e1", "e2"], true)
    expect(isUnseenKey(KEY)).toBe(false)
    // Hidden later with nothing newer than e2: still nothing to flag.
    noteBoard(KEY, ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("ignores a removal and an unchanged board", () => {
    noteBoard(KEY, ["e1", "e2"], false)
    noteBoard(KEY, ["e1"], false)
    noteBoard(KEY, ["e1"], false)
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("keeps a key marked before the board's first note through that baseline", () => {
    markUnseen(KEY)
    noteBoard(KEY, ["e1"], false)
    expect(isUnseenKey(KEY)).toBe(true)
  })

  it("keeps a cleared key clear until something newer than the last note arrives", () => {
    noteBoard(KEY, ["e1"], false)
    noteBoard(KEY, ["e1", "e2"], false)
    clearUnseen(KEY)
    noteBoard(KEY, ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
    noteBoard(KEY, ["e1", "e2", "e3"], false)
    expect(isUnseenKey(KEY)).toBe(true)
  })
})
