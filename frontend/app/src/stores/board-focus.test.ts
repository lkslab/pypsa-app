import { beforeEach, describe, expect, it } from "vitest"
import { requestBoardFocus, takeBoardFocus, useBoardFocus } from "./board-focus"

beforeEach(() => {
  useBoardFocus.setState({ target: null })
})

describe("board focus", () => {
  it("hands the pending entry to the Results view of its path, once", () => {
    requestBoardFocus("results/networks/base.record", "e1")
    expect(takeBoardFocus("results/networks/base.record")).toBe("e1")
    expect(takeBoardFocus("results/networks/base.record")).toBeNull()
  })

  it("keeps a request meant for another network", () => {
    requestBoardFocus("results/networks/base.record", "e1")
    expect(takeBoardFocus("results/networks/other.record")).toBeNull()
    expect(useBoardFocus.getState().target).toEqual({ path: "results/networks/base.record", entryId: "e1" })
  })

  it("replaces an earlier request with the latest", () => {
    requestBoardFocus("results/networks/base.record", "e1")
    requestBoardFocus("results/networks/base.record", "e2")
    expect(takeBoardFocus("results/networks/base.record")).toBe("e2")
  })
})
