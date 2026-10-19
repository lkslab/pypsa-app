import { describe, expect, it } from "vitest"
import { RUN_STATUS_LABEL, runStatusLabel } from "./run-status"

describe("runStatusLabel", () => {
  it("shows Cancelling for a non-terminal run with the flag", () => {
    expect(runStatusLabel("QUEUED", true)).toBe("Cancelling")
    expect(runStatusLabel("RUNNING", true)).toBe("Cancelling")
  })

  it("falls back to the status label without the flag", () => {
    expect(runStatusLabel("RUNNING", false)).toBe("Running")
    expect(runStatusLabel("RUNNING")).toBe("Running")
  })

  it("never shows Cancelling for a terminal run", () => {
    for (const status of ["COMPLETED", "FAILED", "CANCELLED", "CRASHED"] as const) {
      expect(runStatusLabel(status, true)).toBe(RUN_STATUS_LABEL[status])
    }
  })
})
