/**
 * Loading placeholders for the routed pages. These only need to render the right
 * shape, so the tests check structure not styling.
 */
import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { DetailSkeleton, PageSkeleton, SkeletonRows, TableSkeleton } from "./skeletons"

describe("TableSkeleton", () => {
  it("renders the requested row count", () => {
    const { container } = render(<TableSkeleton rows={3} />)
    expect(container.querySelectorAll("tbody tr")).toHaveLength(3)
  })

  it("defaults to five rows", () => {
    const { container } = render(<TableSkeleton />)
    expect(container.querySelectorAll("tbody tr")).toHaveLength(5)
  })

  it("renders the requested column count in every row", () => {
    const { container } = render(<TableSkeleton rows={2} columns={4} />)
    expect(container.querySelectorAll("thead th")).toHaveLength(4)
    for (const row of container.querySelectorAll("tbody tr")) {
      expect(row.querySelectorAll("td")).toHaveLength(4)
    }
  })

  it("draws the shape through a real table so it lines up with ListTable", () => {
    render(<TableSkeleton rows={2} columns={3} />)
    expect(screen.getByRole("table")).toBeInTheDocument()
  })
})

describe("SkeletonRows", () => {
  const inTable = (ui: React.ReactElement) =>
    render(
      <table>
        <tbody>{ui}</tbody>
      </table>,
    )

  it("renders one cell per column in every row", () => {
    const { container } = inTable(<SkeletonRows rows={3} columns={2} />)
    const rows = container.querySelectorAll("tbody tr")
    expect(rows).toHaveLength(3)
    for (const row of rows) expect(row.querySelectorAll("td")).toHaveLength(2)
  })
})

describe("PageSkeleton", () => {
  it("renders without crashing", () => {
    const { container } = render(<PageSkeleton />)
    expect(container.firstChild).toBeTruthy()
  })
})

describe("DetailSkeleton", () => {
  it("renders without crashing", () => {
    const { container } = render(<DetailSkeleton />)
    expect(container.firstChild).toBeTruthy()
  })
})
