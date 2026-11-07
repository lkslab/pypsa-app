/**
 * hideTrailingRef strips a half-written directive off the end of streaming
 * text. Its boundary must agree with REF_PATTERN, which has none of its own:
 * a directive starting right after punctuation is a real partial ref too,
 * not just one after whitespace or at the start of the string.
 */
import { describe, expect, it } from "vitest"
import remarkParse from "remark-parse"
import { unified } from "unified"
import { hideTrailingRef, remarkEntityRefs } from "./remark-entity-refs"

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

describe("a } inside a quoted id", () => {
  it("yields one ref with the whole id", () => {
    const processor = unified().use(remarkParse).use(remarkEntityRefs)
    const tree = processor.runSync(processor.parse(':network{id="a}b.nc"} done'))
    const para = (
      (tree as unknown as { children: unknown[] }).children[0] as {
        children: { type: string; data?: { hProperties: { refid: string } } }[]
      }
    ).children
    const refs = para.filter((n) => n.type === "entityRef")
    expect(refs).toHaveLength(1)
    expect(refs[0].data?.hProperties.refid).toBe("a}b.nc")
  })

  it("hides it while streaming as a partial", () => {
    expect(hideTrailingRef('see :network{id="a}b')).toBe("see ")
    expect(hideTrailingRef('see :network{id="a}b"')).toBe("see ")
    expect(hideTrailingRef('see :network{id="a}b"} ok')).toBe('see :network{id="a}b"} ok')
  })
})

describe("strict refs", () => {
  it.each([":run{}", ':run{other="x"}'])("leaves %s as text", (src) => {
    const processor = unified().use(remarkParse).use(remarkEntityRefs)
    const tree = processor.runSync(processor.parse(`see ${src}`))
    const para = (tree as unknown as { children: { children: { type: string }[] }[] }).children[0]
      .children
    expect(para.some((n) => n.type === "entityRef")).toBe(false)
  })
})
