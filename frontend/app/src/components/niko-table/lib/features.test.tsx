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

describe("nikoTableFeatures", () => {
  it("resolves an unset column filterFn through defaultColumn", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: [
          { accessorKey: "id" },
          { accessorKey: "n" },
        ] as DataTableColumnDef<FixtureRow>[],
        data,
        defaultColumn: { filterFn: "extended" },
      }),
    )

    const column = result.current.getColumn("id")
    expect(column?.getFilterFn()).toBe(extendedFilter)
  })

  it("filters rows with a numberRange column filter", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: [
          { accessorKey: "id" },
          { accessorKey: "n", filterFn: "numberRange" },
        ] as DataTableColumnDef<FixtureRow>[],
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
        columns: [
          { accessorKey: "id" },
          { accessorKey: "n" },
        ] as DataTableColumnDef<FixtureRow>[],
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
        columns: [
          { accessorKey: "id" },
          { accessorKey: "n" },
        ] as DataTableColumnDef<FixtureRow>[],
        data,
      }),
    )

    act(() => {
      result.current.setSorting([{ id: "n", desc: true }])
    })

    const rows = result.current.getRowModel().rows
    expect(rows.map(row => row.original.n)).toEqual([3, 2, 1])
  })

  it("passes through every row when manualPagination is on", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: [
          { accessorKey: "id" },
          { accessorKey: "n" },
        ] as DataTableColumnDef<FixtureRow>[],
        data,
        manualPagination: true,
      }),
    )

    expect(result.current.getRowModel().rows).toHaveLength(data.length)
  })
})

describe("getFilteredRowsExcludingColumn", () => {
  it("applies the other column's filter but ignores the excluded one", () => {
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns: [
          { accessorKey: "id", filterFn: "extended" },
          { accessorKey: "n", filterFn: "numberRange" },
        ] as DataTableColumnDef<FixtureRow>[],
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
