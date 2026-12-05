/**
 * `wildcards` is `Record<string, unknown>`, so an empty object `{}` (a job
 * with no wildcards) is truthy and must not be treated as present — neither
 * the copy text nor a rendered span should mention wildcards for it.
 */
import { render, screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { copyToClipboard } from "@/lib/clipboard"
import { RUN } from "@/test/query-harness"
import { FailureBanner } from "./FailureBanner"

vi.mock("@/lib/clipboard", () => ({ copyToClipboard: vi.fn() }))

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

  it("renders a rule error as an alert with at most three actions and no Open log link", () => {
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
    const alert = screen.getByRole("alert")
    expect(within(alert).getAllByRole("button").length).toBeLessThanOrEqual(3)
    expect(screen.queryByRole("link", { name: /open log/i })).not.toBeInTheDocument()
  })

  it("keeps the actions to three buttons when a traceback is present", () => {
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: {
            ...FAILED_JOB_BASE,
            log_path: "logs/write_output.log",
            traceback: "Traceback (most recent call last):\n  boom",
          },
        }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    const alert = screen.getByRole("alert")
    const actions = within(alert).getAllByRole("button", {
      name: /copy error|show job|view logs/i,
    })
    expect(actions.length).toBeLessThanOrEqual(3)
    expect(screen.queryByRole("link", { name: /open log/i })).not.toBeInTheDocument()
  })

  it("renders the no-rule-error branch as an alert with View logs", () => {
    render(
      <FailureBanner
        run={{ ...RUN, failed_job: null, error: null }}
        job={undefined}
        onOpenLogs={vi.fn()}
        onShowJob={vi.fn()}
      />,
    )
    expect(
      within(screen.getByRole("alert")).getByRole("button", {
        name: "View logs",
      }),
    ).toBeInTheDocument()
  })

  it("copies the rule, wildcards and message", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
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
    await userEvent.click(screen.getByRole("button", { name: /copy error/i }))
    expect(copyToClipboard).toHaveBeenCalledWith("rule: solve_network\nwildcards: region=DE\nboom")
  })

  it("calls onShowJob with the failed job's snakemake_job_id", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    const onShowJob = vi.fn()
    render(
      <FailureBanner
        run={{
          ...RUN,
          failed_job: { ...FAILED_JOB_BASE, snakemake_job_id: 3 },
        }}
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
          failed_job: {
            ...FAILED_JOB_BASE,
            cause_class: cause_class as "unknown" | null,
          },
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
