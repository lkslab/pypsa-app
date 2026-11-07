import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ProjectNameCell } from "./ProjectNameCell"

describe("ProjectNameCell", () => {
  it("shows the glyph only when visibility is shown and the project is instance-visible", () => {
    const { rerender } = render(
      <ProjectNameCell project={{ name: "A", instance_visible: true }} showVisibility />,
    )
    expect(screen.getByLabelText("Visible to everyone on this instance")).toBeInTheDocument()

    rerender(
      <ProjectNameCell project={{ name: "A", instance_visible: true }} showVisibility={false} />,
    )
    expect(screen.queryByLabelText("Visible to everyone on this instance")).not.toBeInTheDocument()
  })

  it("shows the path and the directory-missing badge", () => {
    render(
      <ProjectNameCell
        project={{ name: "A", path: "/w/a", path_missing: true }}
        showVisibility={false}
      />,
    )
    expect(screen.getByText("/w/a")).toBeInTheDocument()
    expect(screen.getByText("directory missing")).toBeInTheDocument()
  })
})
