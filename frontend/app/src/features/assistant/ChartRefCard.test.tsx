/** `ChartRefCard`: a link to the network's Results, and a plain click asks the board to focus the entry. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ChartRefPart } from "@/lib/api/types"
import { renderApp } from "@/test/query-harness"
import { tabHref } from "@/workspace"
import { ChartRefCard } from "./ChartRefCard"

const focus = vi.hoisted(() => vi.fn())
vi.mock("@/features/boards", async (orig) => ({
  ...(await orig<typeof import("@/features/boards")>()),
  requestBoardFocus: focus,
}))

const PART: ChartRefPart = {
  type: "chart-ref",
  project_id: "p1",
  scope_kind: "network",
  scope_id: "results/networks/base.record",
  entry_id: "e1",
  title: "Capacity",
  gist: "What is built",
}

beforeEach(() => focus.mockClear())

describe("ChartRefCard", () => {
  it("links to the network tab on Results", () => {
    renderApp(<ChartRefCard part={PART} />)
    const link = screen.getByRole("link")
    expect(link).toHaveAttribute(
      "href",
      tabHref({ kind: "network", projectId: "p1", path: PART.scope_id }, { section: "results" }),
    )
    expect(link).toHaveTextContent("Capacity")
    expect(link).toHaveTextContent("Open in Results")
  })

  it("requests a focus on a plain click", async () => {
    renderApp(<ChartRefCard part={PART} />)
    await userEvent.click(screen.getByRole("link"))
    expect(focus).toHaveBeenCalledWith("network:results/networks/base.record", "e1")
  })

  it("leaves a modifier click to the browser", async () => {
    renderApp(<ChartRefCard part={PART} />)
    const user = userEvent.setup()
    await user.keyboard("{Control>}")
    await user.click(screen.getByRole("link"))
    expect(focus).not.toHaveBeenCalled()
  })
})
