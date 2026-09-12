/**
 * `wildcards` is `Record<string, unknown>`, so an empty object `{}` (a job
 * with no wildcards) is truthy and must not be treated as present — neither
 * the copy text nor a rendered span should mention wildcards for it.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN } from "@/test/query-harness"
import { FailureBanner } from "./FailureBanner"

const FAILED_JOB_BASE = {
  snakemake_job_id: 1,
  rule: "solve_network",
  error_message: "boom",
  log_path: null,
  traceback: null,
}

describe("FailureBanner", () => {
  it("hides wildcards when the failed job carries none", () => {
    render(
      <FailureBanner
        run={{ ...RUN, failed_job: { ...FAILED_JOB_BASE, wildcards: {} } }}
        onOpenLogs={vi.fn()}
      />,
    )
    expect(screen.queryByText(/wildcards/i)).not.toBeInTheDocument()
  })

  it("shows wildcards when the failed job carries some", () => {
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: { ...FAILED_JOB_BASE, wildcards: { region: "DE" } },
        }}
        onOpenLogs={vi.fn()}
      />,
    )
    expect(screen.getByText("region=DE")).toBeInTheDocument()
  })
})
