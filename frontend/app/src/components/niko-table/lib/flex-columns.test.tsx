/**
 * Seam test for `resolveFlexColumnIds`: it reads `table.options`, `table.state`
 * and column methods, so a real `useTable` instance stands in for a stub.
 */
import { act, renderHook } from "@testing-library/react"
import { useTable } from "@tanstack/react-table"
import { describe, expect, it } from "vitest"
import { resolveFlexColumnIds } from "./flex-columns"
import { nikoTableFeatures } from "./features"
import type { DataTableColumnDef } from "../types"

interface FixtureRow {
  id: string
  name: string
  qty: number
}

const data: FixtureRow[] = [{ id: "1", name: "a", qty: 1 }]

describe("resolveFlexColumnIds", () => {
  it("returns the first resizable unpinned column when nothing is sized", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", id: "id" },
      { accessorKey: "name", id: "name" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
        enableColumnResizing: true,
      }),
    )

    expect(resolveFlexColumnIds(result.current)).toEqual(new Set(["id"]))
  })

  it("returns the meta.flex column instead when one is marked and unsized", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", id: "id" },
      { accessorKey: "qty", id: "qty", meta: { flex: true } },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
        enableColumnResizing: true,
      }),
    )

    expect(resolveFlexColumnIds(result.current)).toEqual(new Set(["qty"]))
  })

  it("returns an empty set when enableColumnResizing is false", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", id: "id" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
        enableColumnResizing: false,
      }),
    )

    expect(resolveFlexColumnIds(result.current).size).toBe(0)
  })

  it("returns an empty set when meta.disableFlexFill is set", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", id: "id" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
        enableColumnResizing: true,
        meta: { disableFlexFill: true },
      }),
    )

    expect(resolveFlexColumnIds(result.current).size).toBe(0)
  })

  it("returns the next eligible column once the first is present in columnSizing", () => {
    const columns: DataTableColumnDef<FixtureRow>[] = [
      { accessorKey: "id", id: "id" },
      { accessorKey: "name", id: "name" },
    ]
    const { result } = renderHook(() =>
      useTable({
        features: nikoTableFeatures,
        columns,
        data,
        enableColumnResizing: true,
      }),
    )

    act(() => {
      result.current.setColumnSizing({ id: 200 })
    })

    expect(resolveFlexColumnIds(result.current)).toEqual(new Set(["name"]))
  })
})
