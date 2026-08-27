import { renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useBreadcrumb, useBreadcrumbStore } from "./breadcrumb"

beforeEach(() => {
  useBreadcrumbStore.setState({ segments: [] })
})

describe("useBreadcrumb", () => {
  it("sets the trailing segments on mount", () => {
    renderHook(() => useBreadcrumb([{ label: "grid.nc", href: "/networks/n1" }]))
    expect(useBreadcrumbStore.getState().segments).toEqual([
      { label: "grid.nc", href: "/networks/n1" },
    ])
  })

  it("clears the segments on unmount", () => {
    const { unmount } = renderHook(() => useBreadcrumb([{ label: "grid.nc" }]))
    unmount()
    expect(useBreadcrumbStore.getState().segments).toEqual([])
  })

  it("follows updated segments across rerenders", () => {
    const { rerender } = renderHook(({ label }) => useBreadcrumb([{ label }]), {
      initialProps: { label: "first" },
    })
    rerender({ label: "second" })
    expect(useBreadcrumbStore.getState().segments).toEqual([{ label: "second" }])
  })

  it("lets the last mounted page win when two pages overlap", () => {
    renderHook(() => useBreadcrumb([{ label: "page one" }]))
    renderHook(() => useBreadcrumb([{ label: "page two" }]))
    expect(useBreadcrumbStore.getState().segments).toEqual([{ label: "page two" }])
  })
})
