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

  it("returns undefined only for an empty basename, keeping a leading-dot name whole", () => {
    expect(stemOf("")).toBeUndefined()
    expect(stemOf(".gitignore")).toBe(".gitignore")
  })
})
