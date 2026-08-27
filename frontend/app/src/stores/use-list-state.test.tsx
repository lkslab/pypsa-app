/**
 * Every list surface — networks, runs and the admin tables — shares this state.
 * It lives in the URL now, so a filtered, sorted page is a shareable address
 * and the back button walks through list refinements the way it walks pages.
 * Column visibility is a device preference and stays out of the URL.
 */
import type { ReactNode } from "react"
import { act, renderHook, waitFor } from "@testing-library/react"
import { MemoryRouter, useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { useListState, useOffsetGuard } from "./use-list-state"

const COLUMNS = [{ value: "name" }, { value: "size" }, { value: "created" }] as const
const DEFAULTS = { sortBy: "created", pageSize: 25, facets: ["visibility"] as const }

const wrapper = (initial = "/networks") =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <MemoryRouter initialEntries={[initial]}>{children}</MemoryRouter>
  }

const setup = (initial?: string) =>
  renderHook(() => ({ s: useListState("networks:list", COLUMNS, DEFAULTS), loc: useLocation() }), {
    wrapper: wrapper(initial),
  })

beforeEach(() => {
  localStorage.clear()
})

describe("useListState", () => {
  it("starts on the declared defaults with every facet empty and a clean URL", () => {
    const { result } = setup()
    expect(result.current.s.list).toMatchObject({
      search: "",
      offset: 0,
      sortBy: "created",
      sortDir: "desc",
      hiddenCols: [],
      visibility: [],
    })
    expect(result.current.s.filtered).toBe(false)
    expect(result.current.loc.search).toBe("")
  })

  it("reads its state back from the URL", () => {
    const { result } = setup("/networks?q=wind&offset=25&sort=name&dir=asc&visibility=public")
    expect(result.current.s.list).toMatchObject({
      search: "wind",
      offset: 25,
      sortBy: "name",
      sortDir: "asc",
      visibility: ["public"],
    })
    expect(result.current.s.filtered).toBe(true)
  })

  it("writes the search to the URL and drops it again when cleared", () => {
    const { result } = setup()
    act(() => result.current.s.setList({ search: "wind", offset: 0 }))
    expect(result.current.loc.search).toBe("?q=wind")
    act(() => result.current.s.setList({ search: "" }))
    expect(result.current.loc.search).toBe("")
  })

  it("keeps default-valued fields out of the URL", () => {
    const { result } = setup()
    act(() => result.current.s.setList({ sortBy: "created", sortDir: "desc", offset: 0 }))
    expect(result.current.loc.search).toBe("")
  })

  it("round-trips a facet as repeated params", () => {
    const { result } = setup()
    act(() => result.current.s.setList({ visibility: ["public", "private"] }))
    expect(result.current.loc.search).toBe("?visibility=public&visibility=private")
    expect(result.current.s.list.visibility).toEqual(["public", "private"])
  })

  it("hides the columns stored for this list, off the URL", () => {
    const { result } = setup()
    act(() => result.current.s.setList({ hiddenCols: ["size"] }))
    expect(result.current.s.visibleColumns.map((c) => c.value)).toEqual(["name", "created"])
    expect(result.current.loc.search).toBe("")
    // A fresh mount reads the preference back from localStorage.
    const { result: fresh } = setup()
    expect(fresh.current.s.list.hiddenCols).toEqual(["size"])
  })

  it("starts a new sort column ascending and flips it on a second click", () => {
    const { result } = setup()
    act(() => result.current.s.toggleSort("name"))
    expect(result.current.s.list).toMatchObject({ sortBy: "name", sortDir: "asc" })
    act(() => result.current.s.toggleSort("name"))
    expect(result.current.s.list).toMatchObject({ sortBy: "name", sortDir: "desc" })
  })

  it("returns to the first page whenever the sort changes", () => {
    const { result } = setup("/networks?offset=50")
    act(() => result.current.s.toggleSort("name"))
    expect(result.current.s.list.offset).toBe(0)
  })

  it("clears search, facets and paging together", () => {
    const { result } = setup("/networks?q=wind&offset=25&visibility=public")
    act(() => result.current.s.clearFilters())
    expect(result.current.loc.search).toBe("")
    expect(result.current.s.filtered).toBe(false)
  })

  it("builds request params from the current state", () => {
    const { result } = setup()
    expect(result.current.s.params).toEqual({
      offset: 0,
      limit: 25,
      sort_by: "created",
      sort_dir: "desc",
      filter_q: undefined,
    })
  })

  it("debounces the search into the request params", async () => {
    const { result } = setup()
    act(() => result.current.s.setList({ search: "coal" }))
    expect(result.current.s.params.filter_q).toBeUndefined()

    await waitFor(() => expect(result.current.s.params.filter_q).toBeDefined(), { timeout: 2000 })
    expect(JSON.parse(result.current.s.params.filter_q!)).toEqual({ type: "text", value: "coal" })
  })
})

describe("useOffsetGuard", () => {
  const guard = (offset: number, total: number, isLoading: boolean) => {
    const patches: { offset: number }[] = []
    renderHook(() => useOffsetGuard(offset, total, isLoading, (p) => patches.push(p)))
    return patches
  }

  it("rewinds an offset that outlived its result set", () => {
    expect(guard(50, 10, false)).toEqual([{ offset: 0 }])
  })

  it("waits for the load to finish before judging", () => {
    expect(guard(50, 10, true)).toEqual([])
  })

  it("leaves an empty result set alone — there is no page to go back to", () => {
    expect(guard(50, 0, false)).toEqual([])
  })

  it("leaves a valid offset alone", () => {
    expect(guard(25, 100, false)).toEqual([])
  })
})
