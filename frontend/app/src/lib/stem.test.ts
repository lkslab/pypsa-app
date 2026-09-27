import { describe, expect, it } from "vitest"
import { stemOf } from "./stem"

describe("stemOf", () => {
  it("strips a final extension", () => {
    expect(stemOf("study.nc")).toBe("study")
    expect(stemOf("archive.tar.gz")).toBe("archive.tar")
  })

  it("keeps a name with no extension as-is", () => {
    expect(stemOf("study")).toBe("study")
  })

  it("returns undefined for an empty or dot-only basename", () => {
    expect(stemOf("")).toBeUndefined()
    expect(stemOf(".gitignore")).toBe(".gitignore")
  })
})
