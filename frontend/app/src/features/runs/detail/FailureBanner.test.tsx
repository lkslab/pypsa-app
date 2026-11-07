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
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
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
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(screen.getByText("region=DE")).toBeInTheDocument()
  })

  it("links Open log to the job's log path and hides it without one", () => {
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: { ...FAILED_JOB_BASE, log_path: "logs/write_output.log" },
        }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(screen.getByRole("link", { name: /open log/i })).toHaveAttribute(
      "href",
      "/api/v1/runs/j1/outputs/logs/write_output.log?format=text",
    )
  })

  it("hides Open log when the failed job has no log_path", () => {
    render(
      <FailureBanner
        run={{ ...RUN, failed_job: FAILED_JOB_BASE }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(screen.queryByRole("link", { name: /open log/i })).not.toBeInTheDocument()
  })

  it("calls onShowJob with the failed job's snakemake_job_id", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const onShowJob = vi.fn()
    render(
      <FailureBanner
        run={{ ...RUN, failed_job: { ...FAILED_JOB_BASE, snakemake_job_id: 3 } }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={onShowJob}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: /show job/i }))
    expect(onShowJob).toHaveBeenCalledWith(3)
  })

  it("shows the cause class badge next to the rule name", () => {
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: { ...FAILED_JOB_BASE, cause_class: "external-transient" },
        }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(screen.getByText("External outage")).toBeInTheDocument()
  })

  it.each(["unknown", null])("shows no cause badge for %s", (cause_class) => {
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: { ...FAILED_JOB_BASE, cause_class: cause_class as "unknown" | null },
        }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(screen.queryByText("External outage")).not.toBeInTheDocument()
    expect(screen.queryByText("unknown")).not.toBeInTheDocument()
  })
})
