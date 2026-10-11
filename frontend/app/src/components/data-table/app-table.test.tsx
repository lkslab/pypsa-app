/**
 * The seam every in-app table renders through. Pins the caller-visible
 * contract: cell order, row click (and its interactive-target guard),
 * getRowId, and the empty state.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { AppTable, type AppTableColumn } from "./app-table"

interface Row {
  id: string
  name: string
}

const columns: AppTableColumn<Row>[] = [{ accessorKey: "name", header: "Name" }]

const abcRows: Row[] = [
  { id: "a", name: "row-a" },
  { id: "b", name: "row-b" },
  { id: "c", name: "row-c" },
]

describe("AppTable rendering", () => {
  it("shows each row's name cell in order", () => {
    render(<AppTable<Row> columns={columns} data={abcRows} />)
    const cells = screen.getAllByRole("cell")
    expect(cells.map(c => c.textContent)).toEqual(["row-a", "row-b", "row-c"])
  })

  it("calls onRowClick with the clicked row's original object", () => {
    const onRowClick = vi.fn()
    render(<AppTable<Row> columns={columns} data={abcRows} onRowClick={onRowClick} />)
    fireEvent.click(screen.getByText("row-b"))
    expect(onRowClick).toHaveBeenCalledWith(abcRows[1], expect.anything())
  })

  it("honours getRowId: the row resolving to id \"b\" carries data-row-id=\"b\"", () => {
    render(<AppTable<Row> columns={columns} data={abcRows} getRowId={row => row.id} />)
    const tr = document.querySelector('[data-row-id="b"]')
    expect(tr).not.toBeNull()
    expect(tr).toHaveTextContent("row-b")
  })

  it("renders the empty state when there are no rows", () => {
    render(<AppTable<Row> columns={columns} data={[]} emptyState={<span>nothing yet</span>} />)
    expect(screen.getByText("nothing yet")).toBeInTheDocument()
  })

  it("ignores a row click landing on an interactive element", () => {
    const onRowClick = vi.fn()
    const actionColumns: AppTableColumn<Row>[] = [
      ...columns,
      {
        id: "actions",
        header: () => null,
        cell: ({ row }) => <button type="button">act-{row.original.name}</button>,
      },
    ]
    render(<AppTable<Row> columns={actionColumns} data={abcRows} onRowClick={onRowClick} />)
    fireEvent.click(screen.getByText("act-row-b"))
    expect(onRowClick).not.toHaveBeenCalled()
  })
})
