import { describe, expect, it } from "vitest"
import { encodeUrlPath } from "./url-path"

describe("encodeUrlPath", () => {
  it("keeps slashes literal while encoding each segment", () => {
    expect(encodeUrlPath("docs/sub/deep.md")).toBe("docs/sub/deep.md")
    expect(encodeUrlPath("my notes/a b.md")).toBe("my%20notes/a%20b.md")
  })

  it("never turns a slash into %2F", () => {
    expect(encodeUrlPath("a/b/c")).not.toContain("%2F")
  })
})
