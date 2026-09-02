/**
 * The table shell behind every list surface. Queries here retry once and do not
 * refetch on focus, so the error row is the only way back from a blip — and the
 * rows are the only way into a network, run or report.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { ApiError } from "@/lib/api/client"
import { ListTable, type ListColumn } from "./list-controls"

interface Row {
  id: string
  name: string
}

const ROWS: Row[] = [
  { id: "n1", name: "grid.nc" },
  { id: "n2", name: "belgium.nc" },
]

const COLUMNS: ListColumn<Row>[] = [
  { value: "snapshots", label: "Snapshots", hint: "Time steps in the network", cell: () => 8760 },
]

const setup = (props: Partial<Parameters<typeof ListTable<Row>>[0]> = {}) =>
  render(
    <TooltipProvider>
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
      />
    </TooltipProvider>,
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
    setup({ onRowClick })

    const row = rowFor("grid.nc")
    row.focus()
    expect(row).toHaveFocus()
    await userEvent.keyboard("{Enter}")

    expect(onRowClick).toHaveBeenCalledWith(ROWS[0])
  })

  it("activates on Space too", async () => {
    const onRowClick = vi.fn()
    setup({ onRowClick })

    rowFor("grid.nc").focus()
    await userEvent.keyboard(" ")
    expect(onRowClick).toHaveBeenCalledWith(ROWS[0])
  })

  it("leaves rows unfocusable when there is nothing to open", () => {
    setup({ onRowClick: undefined })
    expect(rowFor("grid.nc")).not.toHaveAttribute("tabindex")
  })
})

describe("ListTable header hints", () => {
  /** The popup is portalled out of the render container, so go through the document. */
  const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

  it("explains an abstract column label on hover", async () => {
    setup({ columns: COLUMNS })

    await userEvent.hover(screen.getByText("Snapshots"))
    await waitFor(() => expect(tooltip()).not.toBeNull())
    expect(tooltip()).toHaveTextContent("Time steps in the network")
  })

  it("leaves a self-explanatory label without one", async () => {
    setup({ columns: [{ value: "owner", label: "Owner", cell: () => "ada" }] })

    await userEvent.hover(screen.getByText("Owner"))
    expect(tooltip()).toBeNull()
  })

  it("explains the primary column when primaryHint is set", async () => {
    setup({ primaryHint: "The file backing the network" })

    await userEvent.hover(screen.getByText("Name"))
    await waitFor(() => expect(tooltip()).not.toBeNull())
    expect(tooltip()).toHaveTextContent("The file backing the network")
  })
})

describe("ListTable loading", () => {
  it("draws skeleton rows under the real column headers", () => {
    const { container } = setup({ rows: undefined, isLoading: true, columns: COLUMNS })

    expect(screen.getByRole("columnheader", { name: "Name" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Snapshots" })).toBeInTheDocument()

    const bodyRows = container.querySelectorAll("tbody tr")
    expect(bodyRows).toHaveLength(5)
    // Primary column + the optional one + the row-menu column.
    for (const row of bodyRows) expect(row.querySelectorAll("td")).toHaveLength(3)
  })
})
