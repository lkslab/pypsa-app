/**
 * hideTrailingRef strips a half-written directive off the end of streaming
 * text. Its boundary must agree with REF_PATTERN, which has none of its own:
 * a directive starting right after punctuation is a real partial ref too,
 * not just one after whitespace or at the start of the string.
 */
import { describe, expect, it } from "vitest"
import { hideTrailingRef } from "./remark-entity-refs"

describe("hideTrailingRef", () => {
  it("hides a partial ref at the start of the string", () => {
    expect(hideTrailingRef(':run{id="ab')).toBe("")
  })

  it("hides a partial ref after whitespace", () => {
    expect(hideTrailingRef('Starting the run :run{id="ab')).toBe("Starting the run ")
  })

  it("hides a partial ref right after punctuation", () => {
    expect(hideTrailingRef('See the run (:run{id="ab')).toBe("See the run (")
  })

  it("leaves a trailing colon after a word character alone", () => {
    expect(hideTrailingRef("ratio 3:")).toBe("ratio 3:")
  })

  it("leaves complete, non-trailing text untouched", () => {
    expect(hideTrailingRef("Nothing partial here.")).toBe("Nothing partial here.")
  })
})
