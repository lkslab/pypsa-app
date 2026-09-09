/**
 * The seam every in-app table renders through. The one branch worth pinning is
 * the body swap: too small and the virtualizer's fixed-height scroll container
 * would clip a plain list, too large and a non-virtualized body janks.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { DataTableColumnDef } from "@/components/niko-table/types"
import { AppTable, VIRTUALIZE_THRESHOLD } from "./app-table"

interface Row {
  id: string
  name: string
}

const columns: DataTableColumnDef<Row>[] = [{ accessorKey: "name", header: "Name" }]

const makeRows = (n: number): Row[] =>
  Array.from({ length: n }, (_, i) => ({ id: String(i), name: `row-${i}` }))

const marker = () => document.querySelector('[data-slot="app-table"]')

describe("AppTable body selection", () => {
  it("renders the plain body at the threshold", () => {
    render(<AppTable<Row> columns={columns} data={makeRows(VIRTUALIZE_THRESHOLD)} />)
    expect(marker()).toHaveAttribute("data-virtualized", "false")
  })

  it("renders the virtualized body above the threshold", () => {
    render(<AppTable<Row> columns={columns} data={makeRows(VIRTUALIZE_THRESHOLD + 1)} height={400} />)
    expect(marker()).toHaveAttribute("data-virtualized", "true")
  })
})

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
})
