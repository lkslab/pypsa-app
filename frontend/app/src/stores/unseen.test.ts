import { beforeEach, describe, expect, it } from "vitest"
import {
  clearUnseen,
  isUnseenKey,
  isUnseenSection,
  markUnseen,
  noteBoard,
  unseenSectionsOf,
  useUnseenStore,
} from "./unseen"

const KEY = "network:results/networks/base.record"
const RUN = "run:r1"

beforeEach(() => {
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

describe("unseen", () => {
  it("marks and clears a section, dropping the key with its last section", () => {
    markUnseen(KEY, "results")
    expect(isUnseenKey(KEY)).toBe(true)
    expect(isUnseenSection(KEY, "results")).toBe(true)
    expect(useUnseenStore.getState().keys).toEqual({ [KEY]: { results: true } })
    clearUnseen(KEY, "results")
    expect(isUnseenKey(KEY)).toBe(false)
    expect(useUnseenStore.getState().keys).toEqual({})
  })

  it("keeps a run tab's sections apart: clearing Inputs leaves Results and the key", () => {
    markUnseen(RUN, "inputs")
    markUnseen(RUN, "results")
    expect(unseenSectionsOf(useUnseenStore.getState(), RUN)).toEqual({ inputs: true, results: true })
    clearUnseen(RUN, "inputs")
    expect(isUnseenKey(RUN)).toBe(true)
    expect(isUnseenSection(RUN, "inputs")).toBe(false)
    expect(isUnseenSection(RUN, "results")).toBe(true)
  })

  it("answers a stable empty object for a tab with nothing unseen", () => {
    const s = useUnseenStore.getState()
    expect(unseenSectionsOf(s, KEY)).toBe(unseenSectionsOf(s, RUN))
    expect(unseenSectionsOf(s, KEY)).toEqual({})
  })

  it("takes a board's first data as the baseline without marking", () => {
    noteBoard(KEY, "results", ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
    expect(useUnseenStore.getState().baseline[`${KEY}#results`]).toEqual(["e1", "e2"])
  })

  it("marks the section when an entry appears while it is off screen", () => {
    noteBoard(KEY, "results", ["e1"], false)
    noteBoard(KEY, "results", ["e1", "e2"], false)
    expect(useUnseenStore.getState().keys).toEqual({ [KEY]: { results: true } })
    expect(useUnseenStore.getState().baseline[`${KEY}#results`]).toEqual(["e1", "e2"])
  })

  it("does not mark while the section is on screen, but moves the baseline on", () => {
    noteBoard(KEY, "results", ["e1"], false)
    noteBoard(KEY, "results", ["e1", "e2"], true)
    expect(isUnseenKey(KEY)).toBe(false)
    // Off screen later with nothing newer than e2: still nothing to flag.
    noteBoard(KEY, "results", ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("ignores a removal and an unchanged board", () => {
    noteBoard(KEY, "results", ["e1", "e2"], false)
    noteBoard(KEY, "results", ["e1"], false)
    noteBoard(KEY, "results", ["e1"], false)
    expect(isUnseenKey(KEY)).toBe(false)
  })

  it("keeps a section marked before the board's first note through that baseline", () => {
    markUnseen(KEY, "results")
    noteBoard(KEY, "results", ["e1"], false)
    expect(isUnseenSection(KEY, "results")).toBe(true)
  })

  it("keeps a cleared section clear until something newer than the last note arrives", () => {
    noteBoard(KEY, "results", ["e1"], false)
    noteBoard(KEY, "results", ["e1", "e2"], false)
    clearUnseen(KEY, "results")
    noteBoard(KEY, "results", ["e1", "e2"], false)
    expect(isUnseenKey(KEY)).toBe(false)
    noteBoard(KEY, "results", ["e1", "e2", "e3"], false)
    expect(isUnseenSection(KEY, "results")).toBe(true)
  })

  it("keeps a run key's Inputs and Results baselines apart", () => {
    // The Inputs board is known with one entry; the compare board's first note is its own baseline.
    noteBoard(RUN, "inputs", ["i1"], false)
    noteBoard(RUN, "results", ["c1"], false)
    expect(isUnseenKey(RUN)).toBe(false)
    // Each board grows on its own: only the one that grew flags its section.
    noteBoard(RUN, "results", ["c1", "c2"], false)
    expect(useUnseenStore.getState().keys).toEqual({ [RUN]: { results: true } })
    noteBoard(RUN, "inputs", ["i1"], false)
    expect(isUnseenSection(RUN, "inputs")).toBe(false)
    noteBoard(RUN, "inputs", ["i1", "i2"], false)
    expect(useUnseenStore.getState().keys).toEqual({ [RUN]: { inputs: true, results: true } })
  })
})
