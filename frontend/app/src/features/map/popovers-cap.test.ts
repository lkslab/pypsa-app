/**
 * `capped` is the only pure logic in the popovers module. The components
 * themselves just format fields off a `MapGeoResponse` row, which is not
 * worth a render test.
 */
import { describe, expect, it } from "vitest"
import { capped, GROUP_CAP } from "./popovers-cap"

describe("capped", () => {
  it("returns every item and no overflow when under the cap", () => {
    const items = [1, 2, 3]
    expect(capped(items, 6)).toEqual({ shown: [1, 2, 3], more: 0 })
  })

  it("returns every item and no overflow when exactly at the cap", () => {
    const items = [1, 2, 3, 4, 5, 6]
    expect(capped(items, 6)).toEqual({ shown: items, more: 0 })
  })

  it("truncates to the cap and reports the overflow above it", () => {
    const items = [1, 2, 3, 4, 5, 6, 7, 8]
    expect(capped(items, 6)).toEqual({ shown: [1, 2, 3, 4, 5, 6], more: 2 })
  })

  it("defaults to GROUP_CAP when no cap is given", () => {
    const items = Array.from({ length: GROUP_CAP + 3 }, (_, i) => i)
    const { shown, more } = capped(items)
    expect(shown).toHaveLength(GROUP_CAP)
    expect(more).toBe(3)
  })

  it("never mutates the array it was given", () => {
    const items = [1, 2, 3, 4, 5, 6, 7]
    const snapshot = [...items]
    capped(items, 3)
    expect(items).toEqual(snapshot)
  })
})
