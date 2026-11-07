import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN, RUN_JOBS } from "@/test/query-harness"
import { JobDrawer } from "./JobDrawer"

// The Sheet asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

const job = RUN_JOBS.jobs[0]!

describe("JobDrawer", () => {
  it("renders nothing before any job has ever been shown", () => {
    const { container } = render(
      <JobDrawer run={RUN} job={undefined} open={false} onClose={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it("keeps the last-known job's content mounted through a close so the exit animation can play", () => {
    const { rerender } = render(<JobDrawer run={RUN} job={job} open={true} onClose={vi.fn()} />)
    expect(screen.getByRole("heading", { name: job.rule })).toBeInTheDocument()

    // Closing drops `job` to undefined and flips `open` to false in the same
    // render (JobsTab derives both from the same selection). The drawer must
    // not vanish synchronously; it keeps showing the last job while `open`
    // drives the Sheet's own exit animation.
    rerender(<JobDrawer run={RUN} job={undefined} open={false} onClose={vi.fn()} />)
    expect(screen.getByRole("heading", { name: job.rule })).toBeInTheDocument()
  })

  it("shows the cache outcome and reason for a cache-hit job", () => {
    render(<JobDrawer run={RUN} job={job} open={true} onClose={vi.fn()} />)
    expect(job.cache).toBe("HIT")
    expect(screen.getByText("hit")).toBeInTheDocument()
    expect(screen.getByText(job.reason!)).toBeInTheDocument()
  })

  it("shows a dash, not 'not cacheable', for a non-completed job with no cache outcome yet", () => {
    const failed = RUN_JOBS.jobs[2]!
    expect(failed.cache).toBeNull()
    expect(failed.status).toBe("FAILED")
    render(<JobDrawer run={RUN} job={failed} open={true} onClose={vi.fn()} />)
    expect(screen.getByText("Cache").nextElementSibling).toHaveTextContent("–")
    expect(screen.queryByText("not cacheable")).not.toBeInTheDocument()
  })

  it("shows 'not cacheable' for a completed job with no cache outcome", () => {
    const completedUncached = { ...job, cache: null, reason: null }
    render(<JobDrawer run={RUN} job={completedUncached} open={true} onClose={vi.fn()} />)
    expect(screen.getByText("not cacheable")).toBeInTheDocument()
  })

  it("shows a dash when the job has no reason", () => {
    const noReason = { ...job, cache: "STORED" as const, reason: null }
    render(<JobDrawer run={RUN} job={noReason} open={true} onClose={vi.fn()} />)
    expect(screen.getByText("stored")).toBeInTheDocument()
    expect(screen.getByText("Reason").nextElementSibling).toHaveTextContent("–")
  })

  it("shows the cause badge and scheduler job id when present", () => {
    const failed = {
      ...RUN_JOBS.jobs[2]!,
      cause_class: "resource-kill" as const,
      scheduler_job_id: "12345_7",
    }
    render(<JobDrawer run={RUN} job={failed} open={true} onClose={vi.fn()} />)
    expect(screen.getByText("Cause").nextElementSibling).toHaveTextContent("Resource kill")
    expect(screen.getByText("Scheduler job").nextElementSibling).toHaveTextContent("12345_7")
  })

  it("hides the cause and scheduler job rows without them", () => {
    const failed = { ...RUN_JOBS.jobs[2]!, cause_class: null, scheduler_job_id: null }
    render(<JobDrawer run={RUN} job={failed} open={true} onClose={vi.fn()} />)
    expect(screen.queryByText("Cause")).not.toBeInTheDocument()
    expect(screen.queryByText("Scheduler job")).not.toBeInTheDocument()
  })
})
