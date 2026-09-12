import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN, RUN_JOBS } from "@/test/query-harness"
import { JobDrawer } from "./JobDrawer"

// The Sheet asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

const job = RUN_JOBS.jobs[0]!

describe("JobDrawer", () => {
  it("renders nothing before any job has ever been shown", () => {
    const { container } = render(<JobDrawer run={RUN} job={undefined} open={false} onClose={vi.fn()} />)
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
})
