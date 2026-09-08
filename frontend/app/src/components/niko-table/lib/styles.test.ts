import { describe, expect, it } from "vitest"
import { getCommonPinningStyles } from "./styles"
import type { DataTableColumn } from "../types"

interface FixtureRow {
  id: string
}

// Hand-built stub. getCommonPinningStyles only calls getIsPinned, getStart,
// getAfter and getSize, so the stub implements just those four.
function makeColumn(overrides: {
  isPinned: false | "start" | "end"
  start?: number
  after?: number
  size?: number
}): DataTableColumn<FixtureRow> {
  const stub = {
    getIsPinned: () => overrides.isPinned,
    getStart: () => overrides.start ?? 0,
    getAfter: () => overrides.after ?? 0,
    getSize: () => overrides.size ?? 150,
  }
  return stub as unknown as DataTableColumn<FixtureRow>
}

describe("getCommonPinningStyles", () => {
  it("start-pinned column: sticky, left offset, no right", () => {
    const column = makeColumn({ isPinned: "start", start: 40 })
    const styles = getCommonPinningStyles(column)
    expect(styles.position).toBe("sticky")
    expect(styles.left).toBe("40px")
    expect(styles.right).toBeUndefined()
    expect(styles.zIndex).toBe(10)
  })

  it("start-pinned header: zIndex 20", () => {
    const column = makeColumn({ isPinned: "start", start: 40 })
    const styles = getCommonPinningStyles(column, true)
    expect(styles.zIndex).toBe(20)
  })

  it("end-pinned column: right offset, no left", () => {
    const column = makeColumn({ isPinned: "end", after: 24 })
    const styles = getCommonPinningStyles(column)
    expect(styles.right).toBe("24px")
    expect(styles.left).toBeUndefined()
  })

  it("unpinned column returns {}", () => {
    const column = makeColumn({ isPinned: false })
    expect(getCommonPinningStyles(column)).toEqual({})
  })
})
