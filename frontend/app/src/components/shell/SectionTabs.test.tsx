/**
 * The shared detail-view section tab row that sits below the IdentityBar on
 * section surfaces. These tests pin the trigger rendering, the selected state,
 * change on click and the optional per-tab indicator.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { SectionTabs, type SectionDef } from "./SectionTabs"

const RUN_SECTIONS: SectionDef[] = [
  { id: "overview", label: "Overview" },
  { id: "logs", label: "Logs" },
  { id: "workflow", label: "Workflow" },
  { id: "outputs", label: "Outputs" },
  { id: "config", label: "Config" },
]

describe("SectionTabs", () => {
  it("renders one trigger per section with its label", () => {
    render(<SectionTabs sections={RUN_SECTIONS} value="overview" onChange={() => {}} />)
    for (const section of RUN_SECTIONS) {
      expect(screen.getByRole("tab", { name: section.label })).toBeInTheDocument()
    }
  })

  it("marks the value trigger as selected", () => {
    render(<SectionTabs sections={RUN_SECTIONS} value="logs" onChange={() => {}} />)
    expect(screen.getByRole("tab", { name: "Logs" })).toHaveAttribute("aria-selected", "true")
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute(
      "aria-selected",
      "false",
    )
  })

  it("fires onChange with the id when another trigger is clicked", async () => {
    const onChange = vi.fn()
    render(<SectionTabs sections={RUN_SECTIONS} value="overview" onChange={onChange} />)
    await userEvent.click(screen.getByRole("tab", { name: "Workflow" }))
    expect(onChange).toHaveBeenCalledWith("workflow")
  })

  it("renders a section indicator node when present", () => {
    const sections: SectionDef[] = [
      { id: "overview", label: "Overview" },
      {
        id: "workflow",
        label: "Workflow",
        indicator: <span data-testid="fail-dot" />,
      },
    ]
    render(<SectionTabs sections={sections} value="overview" onChange={() => {}} />)
    expect(screen.getByTestId("fail-dot")).toBeInTheDocument()
  })
})
