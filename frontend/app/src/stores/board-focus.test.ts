import { beforeEach, describe, expect, it } from "vitest"
import { requestBoardFocus, takeBoardFocus, useBoardFocus } from "./board-focus"

const BASE = { kind: "network", id: "results/networks/base.record" } as const
const OTHER = { kind: "network", id: "results/networks/other.record" } as const

beforeEach(() => {
  useBoardFocus.setState({ target: null })
})

describe("board focus", () => {
  it("hands the pending entry to the board of its scope, once", () => {
    requestBoardFocus(BASE, "e1")
    expect(takeBoardFocus(BASE)).toBe("e1")
    expect(takeBoardFocus(BASE)).toBeNull()
  })

  it("keeps a request meant for another scope", () => {
    requestBoardFocus(BASE, "e1")
    expect(takeBoardFocus(OTHER)).toBeNull()
    expect(takeBoardFocus({ kind: "run", id: BASE.id })).toBeNull()
    expect(useBoardFocus.getState().target).toEqual({ scope: `network:${BASE.id}`, entryId: "e1" })
  })

  it("replaces an earlier request with the latest", () => {
    requestBoardFocus(BASE, "e1")
    requestBoardFocus(BASE, "e2")
    expect(takeBoardFocus(BASE)).toBe("e2")
  })
})
