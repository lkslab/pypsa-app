import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RUN } from "@/test/query-harness"
import { RunMetaLine } from "./RunMetaLine"

describe("RunMetaLine budget cancel", () => {
  it("shows the budget text for a run cancelled for budget", () => {
    render(<RunMetaLine run={{ ...RUN, cancelled_for_budget: true }} projectName={undefined} />)
    expect(screen.getByText("Cancelled: budget exhausted")).toHaveClass("text-destructive")
  })

  it("omits it otherwise", () => {
    render(<RunMetaLine run={RUN} projectName={undefined} />)
    expect(screen.queryByText("Cancelled: budget exhausted")).not.toBeInTheDocument()
  })
})
