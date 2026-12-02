import { describe, expect, it } from "vitest"
import { JOB_FIELDS, runSection } from "./fields"

describe("runSection", () => {
  it("resolves the retired jobs id to execution", () => {
    expect(runSection.parse("jobs")).toBe("execution")
  })

  it("round-trips the remaining sections and rejects unknown ones", () => {
    expect(runSection.parse(runSection.format("execution"))).toBe("execution")
    expect(runSection.parse("nope")).toBeNull()
  })
})

describe("JOB_FIELDS", () => {
  it("round-trips a job id", () => {
    const codec = JOB_FIELDS[0].codec
    expect(codec.parse(codec.format("7"))).toBe("7")
  })
})
