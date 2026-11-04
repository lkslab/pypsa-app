/**
 * The table shell behind every list surface: the rows are the only way into a
 * network, run or report.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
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

  it("leaves a self-explanatory label without one", () => {
    setup({ columns: [{ value: "owner", label: "Owner", cell: () => "ada" }] })

    expect(screen.getByText("Owner").closest('[data-slot="tooltip-trigger"]')).toBeNull()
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

describe("ListTable without sorting", () => {
  it("renders plain headers and no trailing menu cell", () => {
    const { container } = setup({
      columns: [{ ...COLUMNS[0], sortField: "snapshots" }],
      primarySortField: undefined,
      sortBy: undefined,
      sortDir: undefined,
      onSort: undefined,
      rowMenu: undefined,
    })

    expect(screen.getByRole("columnheader", { name: "Name" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Name|Snapshots/ })).not.toBeInTheDocument()
    expect(container.querySelectorAll("tbody tr")[0].querySelectorAll("td")).toHaveLength(2)
  })
})
