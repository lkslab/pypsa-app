/**
 * Every list surface — networks, runs and the admin tables — shares this state.
 * It is also the clearest example of the failure mode tsc cannot see: the hook
 * throws without a TabProvider, so a component mounted outside an editor group
 * breaks at runtime with a green build.
 */
import type { ReactNode } from "react"
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { TabProvider } from "@/stores/tab-context"
import { useTabStore, type TabEntry } from "@/stores/tabs"
import { useListState, useOffsetGuard } from "./use-list-state"

const COLUMNS = [{ value: "name" }, { value: "size" }, { value: "created" }] as const
const DEFAULTS = { sortBy: "created", pageSize: 25, facets: ["visibility"] as const }

/** Mirrors EditorGroup: subscribes to the store so the provider hands down fresh state. */
function InTab({ children }: { children: ReactNode }) {
  const group = useTabStore((s) => s.groups[0]!)
  const entry = group.entries.find((e) => e.key === group.activeKey) as TabEntry
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

const setup = () => renderHook(() => useListState("networks:list", COLUMNS, DEFAULTS), { wrapper: InTab })

beforeEach(() => {
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  // The workspace starts empty now, and InTab needs an active tab to hand down.
  useTabStore.getState().open({ kind: "network", networkId: "n1" })
})

describe("useListState", () => {
  it("refuses to run outside an editor group rather than reading the wrong tab", () => {
    expect(() => renderHook(() => useListState("networks:list", COLUMNS, DEFAULTS))).toThrow(
      /inside an editor group/,
    )
  })

  it("starts on the declared defaults with every facet empty", () => {
    const { result } = setup()
    expect(result.current.list).toMatchObject({
      search: "",
      offset: 0,
      sortBy: "created",
      sortDir: "desc",
      hiddenCols: [],
      visibility: [],
    })
    expect(result.current.filtered).toBe(false)
  })

  it("hides the columns the tab stored as hidden", () => {
    const { result } = setup()
    act(() => result.current.setList({ hiddenCols: ["size"] }))
    expect(result.current.visibleColumns.map((c) => c.value)).toEqual(["name", "created"])
  })

  it("starts a new sort column ascending and flips it on a second click", () => {
    const { result } = setup()
    act(() => result.current.toggleSort("name"))
    expect(result.current.list).toMatchObject({ sortBy: "name", sortDir: "asc" })

    act(() => result.current.toggleSort("name"))
    expect(result.current.list).toMatchObject({ sortBy: "name", sortDir: "desc" })
  })

  it("returns to the first page whenever the sort changes", () => {
    const { result } = setup()
    act(() => result.current.setList({ offset: 50 }))
    act(() => result.current.toggleSort("name"))
    expect(result.current.list.offset).toBe(0)
  })

  it("reports itself filtered on search or on a facet", () => {
    const { result } = setup()
    act(() => result.current.setList({ search: "coal" }))
    expect(result.current.filtered).toBe(true)

    act(() => result.current.clearFilters())
    expect(result.current.filtered).toBe(false)

    act(() => result.current.setList({ visibility: ["public"] }))
    expect(result.current.filtered).toBe(true)
  })

  it("clears search, facets and paging together", () => {
    const { result } = setup()
    act(() => result.current.setList({ search: "coal", visibility: ["public"], offset: 25 }))
    act(() => result.current.clearFilters())
    expect(result.current.list).toMatchObject({ search: "", visibility: [], offset: 0 })
  })

  it("builds request params from the current state", () => {
    const { result } = setup()
    expect(result.current.params).toMatchObject({
      offset: 0,
      limit: 25,
      sort_by: "created",
      sort_dir: "desc",
      filter_q: undefined,
    })
  })

  it("debounces the search into the request params", async () => {
    const { result } = setup()
    act(() => result.current.setList({ search: "coal" }))
    expect(result.current.params.filter_q).toBeUndefined()

    await waitFor(() => expect(result.current.params.filter_q).toBeDefined(), { timeout: 2000 })
    expect(JSON.parse(result.current.params.filter_q!)).toEqual({ type: "text", value: "coal" })
  })

  it("keeps two tabs on the same list independent", () => {
    const { result } = setup()
    act(() => result.current.toggleSort("name"))

    useTabStore.getState().open({ kind: "network", networkId: "n2" })
    const { result: other } = renderHook(
      () => useListState("networks:list", COLUMNS, DEFAULTS),
      { wrapper: InTab },
    )
    expect(other.current.list.sortBy).toBe("created")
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
