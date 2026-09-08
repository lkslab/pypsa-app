/**
 * Seam test for the v9 feature registry: drives a real `useTable` instance
 * with `nikoTableFeatures` so behavior tsc cannot see (filter/sort/pagination
 * wiring) gets exercised end to end.
 */
import { act, renderHook } from "@testing-library/react"
import { useTable } from "@tanstack/react-table"
import { describe, expect, expectTypeOf, it } from "vitest"
import { nikoTableFeatures } from "./features"
import { extendedFilter } from "./filter-functions"
import { getFilteredRowsExcludingColumn } from "./filter-rows"
import type { DataTableColumnDef } from "../types"

interface FixtureRow {
  id: string
  n: number
}

const data: FixtureRow[] = [
  { id: "row-0", n: 1 },
  { id: "row-1", n: 2 },
  { id: "row-2", n: 3 },
]

const idAndNColumns: DataTableColumnDef<FixtureRow>[] = [
  { accessorKey: "id" },
  { accessorKey: "n" },
]

describe("nikoTableFeatures", () => {
  it("resolves an unset column filterFn through defaultColumn", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: idAndNColumns,
        data,
        defaultColumn: { filterFn: "extended" },
      }),
    )

    const column = result.current.getColumn("id")
    expect(column?.getFilterFn()).toBe(extendedFilter)
  })

  it("filters rows with a numberRange column filter", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id" },
      { accessorKey: "n", filterFn: "numberRange" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
      }),
    )

    act(() => {
      result.current.setColumnFilters([{ id: "n", value: [2, 3] }])
    })

    const rows = result.current.getRowModel().rows
    expect(rows.map(row => row.original.n)).toEqual([2, 3])
  })

  it("keeps only the matching row for a named global filter", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: idAndNColumns,
        data,
        globalFilterFn: "global",
      }),
    )

    act(() => {
      result.current.setGlobalFilter("row-1")
    })

    const rows = result.current.getRowModel().rows
    expect(rows).toHaveLength(1)
    expect(rows[0]?.original.id).toBe("row-1")
  })

  it("reorders rows on sorting", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: idAndNColumns,
        data,
      }),
    )

    act(() => {
      result.current.setSorting([{ id: "n", desc: true }])
    })

    const rows = result.current.getRowModel().rows
    expect(rows.map(row => row.original.n)).toEqual([3, 2, 1])
  })

  it("sorts a string column naturally and case-insensitively under sortFn 'auto'", () => {
    interface LabelRow {
      id: string
      label: string
    }

    const labelData: LabelRow[] = [
      { id: "a", label: "item10" },
      { id: "b", label: "item2" },
      { id: "c", label: "Item1" },
    ]
    const columns: DataTableColumnDef<LabelRow>[] = [
      { accessorKey: "id" },
      { accessorKey: "label" },
    ]

    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data: labelData,
      }),
    )

    act(() => {
      result.current.setSorting([{ id: "label", desc: false }])
    })

    const rows = result.current.getRowModel().rows
    expect(rows.map(row => row.original.label)).toEqual([
      "Item1",
      "item2",
      "item10",
    ])
  })

  it("auto-aggregates a numeric column on a grouped row", () => {
    interface GroupRow {
      group: string
      n: number
    }

    const groupData: GroupRow[] = [
      { group: "a", n: 1 },
      { group: "a", n: 2 },
      { group: "b", n: 3 },
    ]
    const columns: DataTableColumnDef<GroupRow>[] = [
      { accessorKey: "group" },
      { accessorKey: "n" },
    ]

    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data: groupData,
      }),
    )

    act(() => {
      result.current.setGrouping(["group"])
    })

    const groupRow = result.current
      .getRowModel()
      .rows.find(
        row => row.getIsGrouped() && row.getValue("group") === "a",
      )

    expect(groupRow).toBeDefined()
    const cell = groupRow
      ?.getAllCells()
      .find(candidate => candidate.column.id === "n")
    expect(cell?.getIsAggregated()).toBe(true)
    expect(groupRow?.getValue("n")).toBe(3)
  })

  it("passes through every row when manualPagination is on", () => {
    const manyRows: FixtureRow[] = Array.from({ length: 25 }, (_, i) => ({
      id: `row-${i}`,
      n: i,
    }))
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: idAndNColumns,
        data: manyRows,
        manualPagination: true,
      }),
    )

    expect(result.current.getRowModel().rows).toHaveLength(manyRows.length)
  })
})

describe("getFilteredRowsExcludingColumn", () => {
  it("applies the other column's filter but ignores the excluded one", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", filterFn: "extended" },
      { accessorKey: "n", filterFn: "numberRange" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
      }),
    )

    const table = result.current
    const coreRows = table.getCoreRowModel().rows
    const columnFilters = [
      { id: "id", value: "row-0" },
      { id: "n", value: [2, 3] },
    ]

    const filtered = getFilteredRowsExcludingColumn(
      table,
      coreRows,
      "n",
      columnFilters,
      undefined,
    )

    // The "n" filter (excluded) is ignored; only the "id" filter applies.
    expect(filtered.map(row => row.original.id)).toEqual(["row-0"])
  })
})

describe("DataTableColumnDef filterFn (type-level)", () => {
  it("accepts a registered filter name and rejects an unregistered one", () => {
    expectTypeOf<{
      accessorKey: "id"
      filterFn: "extended"
    }>().toExtend<DataTableColumnDef<FixtureRow>>()

    expectTypeOf<{
      accessorKey: "id"
      filterFn: "includesString"
    }>().not.toExtend<DataTableColumnDef<FixtureRow>>()
  })
})
