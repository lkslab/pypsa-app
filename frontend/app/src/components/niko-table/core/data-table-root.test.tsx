/**
 * Seam test for `DataTableRoot` on v9's `useTable`: renders the root with a
 * probe child that reads `useDataTable()` and writes what it sees into the
 * DOM, so behavior tsc cannot see (pagination, pinning, selection, sorting,
 * meta passthrough) gets exercised end to end.
 */
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { DataTableRoot } from "./data-table-root"
import { useDataTable } from "./data-table-context"
import type { DataTableColumnDef } from "../types"

// Task 3 owns the v9 migration of these two hooks; stub them here so this
// seam test exercises DataTableRoot/DataTableContext in isolation instead of
// tripping over their still-v8-typed `table.getState()` calls.
vi.mock("../hooks/use-generated-options", () => ({
  useGeneratedOptions: () => ({}),
}))
vi.mock("../lib/use-header-min-widths", () => ({
  useHeaderMinWidths: () => new Map(),
}))

interface FixtureRow {
  id: string
  name: string
  n: number
}

function makeRows(count: number): FixtureRow[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `row-${i}`,
    name: `Row ${i}`,
    n: i,
  }))
}

const columns: DataTableColumnDef<FixtureRow>[] = [
  { id: "select" },
  { accessorKey: "name", id: "name" },
  { accessorKey: "n", id: "n" },
]

function Probe() {
  const { table } = useDataTable<FixtureRow>()
  return (
    <div data-testid="probe">
      <span data-testid="row-count">{table.getRowModel().rows.length}</span>
      <span data-testid="pinning-start">
        {JSON.stringify(table.state.columnPinning.start)}
      </span>
      <span data-testid="sorted-ns">
        {JSON.stringify(table.getRowModel().rows.map(row => row.original.n))}
      </span>
      <span data-testid="disable-flex-fill">
        {String(table.options.meta?.disableFlexFill)}
      </span>
      <button
        data-testid="toggle-row-0"
        onClick={() => table.getRowModel().rows[0]?.toggleSelected()}
      >
        toggle row 0
      </button>
      <button
        data-testid="toggle-sort-n"
        onClick={() => table.getColumn("n")?.toggleSorting()}
      >
        toggle sort n
      </button>
    </div>
  )
}

describe("DataTableRoot", () => {
  it("shows every row when pagination is off", () => {
    const data = makeRows(25)
    render(
      <DataTableRoot columns={columns} data={data}>
        <Probe />
      </DataTableRoot>,
    )
    expect(screen.getByTestId("row-count")).toHaveTextContent("25")
  })

  it("prepends the select system column to a start-pinned data column", () => {
    const data = makeRows(3)
    render(
      <DataTableRoot
        columns={columns}
        data={data}
        initialState={{ columnPinning: { start: ["name"], end: [] } }}
      >
        <Probe />
      </DataTableRoot>,
    )
    expect(screen.getByTestId("pinning-start")).toHaveTextContent(
      JSON.stringify(["select", "name"]),
    )
  })

  it("fires onRowSelection with the toggled row's original, not on mount", () => {
    const data = makeRows(3)
    const onRowSelection = vi.fn()
    render(
      <DataTableRoot
        columns={columns}
        data={data}
        onRowSelection={onRowSelection}
      >
        <Probe />
      </DataTableRoot>,
    )
    expect(onRowSelection).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId("toggle-row-0"))

    expect(onRowSelection).toHaveBeenCalledWith([data[0]])
  })

  it("applies controlled sorting state and forwards sort toggles", () => {
    const data = makeRows(5)
    const onSortingChange = vi.fn()
    render(
      <DataTableRoot
        columns={columns}
        data={data}
        config={{ enableSorting: true }}
        state={{ sorting: [{ id: "n", desc: true }] }}
        onSortingChange={onSortingChange}
      >
        <Probe />
      </DataTableRoot>,
    )
    const descendingNs = data.map(row => row.n).sort((a, b) => b - a)
    expect(screen.getByTestId("sorted-ns")).toHaveTextContent(
      JSON.stringify(descendingNs),
    )

    fireEvent.click(screen.getByTestId("toggle-sort-n"))

    expect(onSortingChange).toHaveBeenCalled()
  })

  it("passes meta through to table.options.meta", () => {
    const data = makeRows(2)
    render(
      <DataTableRoot columns={columns} data={data} meta={{ disableFlexFill: true }}>
        <Probe />
      </DataTableRoot>,
    )
    expect(screen.getByTestId("disable-flex-fill")).toHaveTextContent("true")
  })
})
