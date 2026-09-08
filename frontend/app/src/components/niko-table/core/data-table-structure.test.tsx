/**
 * Seam test for the body/header structures on v9's `useTable`: composes
 * `DataTableRoot` + `DataTable` + `DataTableHeader` + `DataTableBody` /
 * `DataTableVirtualizedBody` the same way `AppTable` does, and renders with
 * `@testing-library/react` - assertions on rendered text and inline styles.
 */
import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { DataTable } from "./data-table"
import { DataTableRoot } from "./data-table-root"
import { DataTableBody, DataTableHeader } from "./data-table-structure"
import { DataTableVirtualizedBody } from "./data-table-virtualized-structure"
import type { DataTableColumnDef } from "../types"

interface FixtureRow {
  id: string
  kind: string
  name: string
}

function makeRows(count: number): FixtureRow[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `row-${i}`,
    kind: "item",
    name: `Row ${i}`,
  }))
}

const columns: DataTableColumnDef<FixtureRow>[] = [
  { accessorKey: "kind", id: "kind" },
  { accessorKey: "name", id: "name" },
]

describe("DataTableHeader + DataTableBody", () => {
  it("renders each column's header and every row's cells in data order", () => {
    const data = [
      { id: "1", kind: "fruit", name: "Apple" },
      { id: "2", kind: "veg", name: "Carrot" },
    ]
    render(
      <DataTableRoot columns={columns} data={data}>
        <DataTable>
          <DataTableHeader />
          <DataTableBody />
        </DataTable>
      </DataTableRoot>,
    )

    const headerCells = screen.getAllByRole("columnheader")
    expect(headerCells.map(cell => cell.textContent)).toEqual(["kind", "name"])

    const rows = screen.getAllByRole("row").slice(1) // drop the header row
    expect(rows.map(row => within(row).getAllByRole("cell").map(c => c.textContent))).toEqual([
      ["fruit", "Apple"],
      ["veg", "Carrot"],
    ])
  })

  it("renders a start-pinned column's header and body cells with position: sticky", () => {
    const data = makeRows(2)
    render(
      <DataTableRoot
        columns={columns}
        data={data}
        initialState={{ columnPinning: { start: ["name"], end: [] } }}
      >
        <DataTable>
          <DataTableHeader />
          <DataTableBody />
        </DataTable>
      </DataTableRoot>,
    )

    const headerCell = document.querySelector('th[data-col-id="name"]')
    expect(headerCell).toHaveStyle({ position: "sticky" })

    const bodyCell = document.querySelector('td[data-col-id="name"]')
    expect(bodyCell).toHaveStyle({ position: "sticky" })
  })

  it("groups rows, shows the leaf count, and expands to reveal leaves on click", () => {
    const data = [
      { id: "1", kind: "fruit", name: "Apple" },
      { id: "2", kind: "fruit", name: "Banana" },
      { id: "3", kind: "veg", name: "Carrot" },
    ]
    render(
      <DataTableRoot
        columns={columns}
        data={data}
        config={{ enableGrouping: true }}
        initialState={{ grouping: ["kind"] }}
      >
        <DataTable>
          <DataTableHeader />
          <DataTableBody />
        </DataTable>
      </DataTableRoot>,
    )

    const fruitGroupCount = screen.getByText("(2)")
    expect(fruitGroupCount).toBeInTheDocument()
    expect(screen.getByText("(1)")).toBeInTheDocument()
    expect(screen.queryByText("Apple")).not.toBeInTheDocument()

    const fruitRow = fruitGroupCount.closest("tr") as HTMLElement
    fireEvent.click(
      within(fruitRow).getByRole("button", { name: /expand group/i }),
    )

    expect(screen.getByText("Apple")).toBeInTheDocument()
    expect(screen.getByText("Banana")).toBeInTheDocument()
  })
})

describe("DataTableVirtualizedBody", () => {
  it("renders the first rows' values inside a container of the given height", () => {
    const data = makeRows(50)

    // jsdom never lays out real pixel sizes - `useVirtualizer` measures the
    // scroll element via `offsetHeight` and renders nothing without a stub.
    const originalHeight = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      "offsetHeight",
    )
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      value: 300,
    })

    try {
      render(
        <DataTableRoot columns={columns} data={data}>
          <DataTable height={300}>
            <DataTableHeader />
            {/* fixedRowHeight skips per-row ResizeObserver measurement - jsdom
                never lays out real heights, so measured mode would collapse
                every row to zero and desync the virtualizer's positions. */}
            <DataTableVirtualizedBody fixedRowHeight />
          </DataTable>
        </DataTableRoot>,
      )

      const container = document.querySelector(
        '[data-slot="table-container"]',
      ) as HTMLElement
      expect(container).toHaveStyle({ height: "300px" })
      expect(within(container).getByText("Row 0")).toBeInTheDocument()
    } finally {
      if (originalHeight) {
        Object.defineProperty(
          HTMLElement.prototype,
          "offsetHeight",
          originalHeight,
        )
      }
    }
  })
})
