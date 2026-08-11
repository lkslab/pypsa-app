/**
 * The table shell behind every list surface. Queries here retry once and do not
 * refetch on focus, so the error row is the only way back from a blip — and the
 * rows are the only way into a network, run or report.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api/client"
import { ListTable } from "./list-controls"

interface Row {
  id: string
  name: string
}

const ROWS: Row[] = [
  { id: "n1", name: "grid.nc" },
  { id: "n2", name: "belgium.nc" },
]

const setup = (props: Partial<Parameters<typeof ListTable<Row>>[0]> = {}) =>
  render(
    <ListTable<Row>
      columns={[]}
      rows={ROWS}
      isLoading={false}
      error={null}
      errorLabel="networks"
      primaryHeader="Name"
      primarySortField="name"
      sortBy="name"
      sortDir="asc"
      onSort={vi.fn()}
      rowKey={(r) => r.id}
      renderPrimaryCell={(r) => r.name}
      rowMenu={() => null}
      empty={<span>No networks yet</span>}
      {...props}
    />,
  )

describe("ListTable error row", () => {
  it("offers a way back from a failed load", async () => {
    const onRetry = vi.fn()
    setup({ rows: undefined, error: new Error("boom"), onRetry })

    await userEvent.click(screen.getByRole("button", { name: /try again/i }))
    expect(onRetry).toHaveBeenCalled()
  })

  it("does not show a raw validation payload", () => {
    const detail = JSON.stringify([{ loc: ["query", "limit"], msg: "bad" }])
    setup({ rows: undefined, error: new ApiError(422, detail) })

    expect(screen.getByText(/could not load networks/i)).toBeInTheDocument()
    expect(screen.queryByText(/loc/)).not.toBeInTheDocument()
  })

  it("distinguishes a dead backend from an empty list", () => {
    setup({ rows: undefined, error: new Error("boom") })
    expect(screen.queryByText("No networks yet")).not.toBeInTheDocument()
  })
})

/** The <tr> for a row, which is what carries the keyboard affordance. */
const rowFor = (name: string) => screen.getByText(name).closest("tr") as HTMLElement

describe("ListTable rows", () => {
  it("opens a row with the keyboard", async () => {
    const onRowClick = vi.fn()
    const onRowDoubleClick = vi.fn()
    setup({ onRowClick, onRowDoubleClick })

    const row = rowFor("grid.nc")
    row.focus()
    expect(row).toHaveFocus()
    await userEvent.keyboard("{Enter}")

    // Enter keeps the tab, matching double-click — a keyboard user has no way
    // to express "preview".
    expect(onRowDoubleClick).toHaveBeenCalledWith(ROWS[0])
    expect(onRowClick).not.toHaveBeenCalled()
  })

  it("activates on Space too", async () => {
    const onRowDoubleClick = vi.fn()
    setup({ onRowClick: vi.fn(), onRowDoubleClick })

    rowFor("grid.nc").focus()
    await userEvent.keyboard(" ")
    expect(onRowDoubleClick).toHaveBeenCalledWith(ROWS[0])
  })

  it("leaves rows unfocusable when there is nothing to open", () => {
    setup({ onRowClick: undefined })
    expect(rowFor("grid.nc")).not.toHaveAttribute("tabindex")
  })
})
