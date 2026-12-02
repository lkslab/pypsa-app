import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  setFocusedFields,
  useDescriptor,
  useProjectId,
  useScratch,
  useSetFields,
  useTabField,
} from "./hooks"
import { EXECUTION_SCRATCH } from "@/features/runs/scratch"
import { resolveTab, tabHref } from "./codec"
import { parseProjectTabs } from "./persistence"
import { useTabStore } from "./store"
import { TabProvider } from "./TabProvider"
import type { TabEntry } from "./types"

const NET: TabEntry = {
  key: "network:n1",
  desc: { kind: "network", path: "n1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}
const RUN: TabEntry = {
  key: "run:r1",
  desc: { kind: "run", runId: "r1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

const seed = (entries: TabEntry[], activeKey: string) =>
  useTabStore.setState({
    projects: { p1: { groups: [{ id: "g1", entries, activeKey }], focusedGroupId: "g1" } },
    activeProjectId: "p1",
  })

const stored = (key: string) =>
  useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === key)!

/** Re-reads the entry from the store so the provider sees every write. */
function Live({ entryKey, children }: { entryKey: string; children: ReactNode }) {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === entryKey)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

const inTab = (entryKey: string) =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <Live entryKey={entryKey}>{children}</Live>
  }

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  seed([NET, RUN], NET.key)
})

describe("useTabField", () => {
  it("returns the kind's table default for an absent field", () => {
    const { result } = renderHook(() => [useTabField("section")[0], useTabField("pie")[0]], {
      wrapper: inTab(NET.key),
    })
    expect(result.current).toEqual(["results", true])
  })

  it("writes the field and deletes the key again when set to the default", () => {
    const { result } = renderHook(() => useTabField("pie"), { wrapper: inTab(NET.key) })
    act(() => result.current[1](false))
    expect(result.current[0]).toBe(false)
    expect(stored(NET.key).state.fields).toEqual({ pie: "0" })
    act(() => result.current[1](true))
    expect(result.current[0]).toBe(true)
    expect(stored(NET.key).state.fields).toEqual({})
  })

  it("round-trips an enum field, eliding the default member", () => {
    const { result } = renderHook(() => useTabField("section"), { wrapper: inTab(NET.key) })
    act(() => result.current[1]("tables"))
    expect(result.current[0]).toBe("tables")
    expect(stored(NET.key).state.fields).toEqual({ section: "tables" })
    act(() => result.current[1]("results"))
    expect(stored(NET.key).state.fields).toEqual({})
  })

  it("yields the default for a stored value the codec rejects", () => {
    seed([{ ...NET, state: { fields: { pie: "maybe" } as never, scratch: {} } }], NET.key)
    const { result } = renderHook(() => useTabField("pie")[0], { wrapper: inTab(NET.key) })
    expect(result.current).toBe(true)
  })

  it("keeps a structured value's identity across renders", () => {
    seed([{ ...NET, state: { fields: { hidden: "Line%3A,Link%3AH2" }, scratch: {} } }], NET.key)
    const { result, rerender } = renderHook(() => useTabField("hidden")[0], {
      wrapper: inTab(NET.key),
    })
    const first = result.current
    expect(first).toEqual(["Line:", "Link:H2"])
    rerender()
    expect(result.current).toBe(first)
  })

  it("types the values of a resolved ?pie=0&section=tables location", () => {
    const resolved = resolveTab("/projects/p1/networks/n1", "pie=0&section=tables")!
    expect(resolved.fields).toEqual(expect.objectContaining({ pie: "0", section: "tables" }))
    seed([{ ...NET, state: { fields: { pie: "0", section: "tables" }, scratch: {} } }], NET.key)
    const { result } = renderHook(() => [useTabField("pie")[0], useTabField("section")[0]], {
      wrapper: inTab(NET.key),
    })
    expect(result.current).toEqual([false, "tables"])
  })

  it("throws for a field the tab's kind does not declare", () => {
    const quiet = () => {}
    const spy = vi.spyOn(console, "error").mockImplementation(quiet)
    expect(() => renderHook(() => useTabField("pie"), { wrapper: inTab(RUN.key) })).toThrow(
      /declares no field "pie"/,
    )
    spy.mockRestore()
  })
})

describe("field urls", () => {
  it("omits defaults and drops a rejected value", () => {
    expect(tabHref(NET.desc, { pie: "1", section: "results" })).toBe("/projects/p1/networks/n1")
    expect(tabHref(NET.desc, { pie: "0", section: "tables" })).toBe(
      "/projects/p1/networks/n1?section=tables&pie=0",
    )
    expect(tabHref(NET.desc, { pie: "maybe" })).toBe("/projects/p1/networks/n1")
  })
})

describe("useScratch", () => {
  it("yields the section's initial value for an empty slot and merges typed patches", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN.key) })
    expect(result.current[0]).toEqual(EXECUTION_SCRATCH.initial)
    act(() => result.current[1]({ dimCached: true }))
    expect(result.current[0]).toEqual({ ...EXECUTION_SCRATCH.initial, dimCached: true })
    expect(stored(RUN.key).state.scratch).toEqual({ execution: { dimCached: true } })
  })

  it("keeps slots apart", () => {
    const { result } = renderHook(
      () => ({ execution: useScratch("execution"), config: useScratch("config") }),
      { wrapper: inTab(RUN.key) },
    )
    act(() => result.current.execution[1]({ row: "x" }))
    expect(result.current.execution[0].row).toBe("x")
    expect(result.current.config[0]).toEqual({ lens: "deviations", compareId: "" })
  })

  it("lands two patches made in one event, through a stable setter", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN.key) })
    const setter = result.current[1]
    act(() => {
      setter({ row: "a" })
      setter({ dimCached: true })
    })
    expect(result.current[0]).toEqual({ ...EXECUTION_SCRATCH.initial, row: "a", dimCached: true })
    expect(result.current[1]).toBe(setter)
  })

  it("hands an updater the current slot", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN.key) })
    act(() => {
      result.current[1]({ row: "ab" })
      result.current[1]((cur) => ({ row: `${cur.row}c` }))
    })
    expect(result.current[0].row).toBe("abc")
  })

  it("lands two nested updater writes made in one act", () => {
    const { result } = renderHook(() => useScratch("tables"), { wrapper: inTab(NET.key) })
    act(() => {
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, offset: 1 } }))
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, search: "s" } }))
    })
    expect(result.current[0]).toEqual({ k: { offset: 1, search: "s" } })
    expect(stored(NET.key).state.scratch).toEqual({ tables: { k: { offset: 1, search: "s" } } })
  })

  it("falls back to initial for a stale persisted slot", () => {
    const blob = {
      groups: [
        {
          id: "g1",
          entries: [
            { ...RUN, state: { fields: {}, scratch: { execution: { row: 3, dimCached: "no" } } } },
          ],
          activeKey: RUN.key,
        },
      ],
      focusedGroupId: "g1",
    }
    useTabStore.setState({ projects: { p1: parseProjectTabs(blob, "p1") }, activeProjectId: "p1" })
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN.key) })
    expect(result.current[0]).toEqual(EXECUTION_SCRATCH.initial)
  })

  it("rejects a section that carries no scratch at the type level", () => {
    const useOverview = () => {
      // @ts-expect-error overview declares no scratch
      useScratch("overview")
    }
    expect(useOverview).toBeTypeOf("function")
  })
})

describe("useDescriptor", () => {
  it("narrows to the tab's kind", () => {
    const { result } = renderHook(() => useDescriptor("network"), { wrapper: inTab(NET.key) })
    expect(result.current.path).toBe("n1")
  })

  it("throws on a kind mismatch", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => renderHook(() => useDescriptor("report"), { wrapper: inTab(NET.key) })).toThrow(
      /Expected a report/,
    )
    spy.mockRestore()
  })
})

describe("useProjectId", () => {
  it("reads the active project and is undefined with none", () => {
    useTabStore.setState({ projects: {}, activeProjectId: null })
    const { result } = renderHook(() => useProjectId())
    expect(result.current).toBeUndefined()
    act(() => useTabStore.getState().setActiveProject("p1"))
    expect(result.current).toBe("p1")
  })
})

describe("useSetFields", () => {
  it("patches this tab inside a provider, not the focused one", () => {
    seed([NET, RUN], NET.key)
    const { result } = renderHook(() => useSetFields(), { wrapper: inTab(RUN.key) })
    act(() => result.current({ section: "execution" }))
    expect(stored(RUN.key).state.fields).toEqual({ section: "execution" })
    expect(stored(NET.key).state.fields).toEqual({})
  })

  it("falls back to the focused tab outside a provider", () => {
    const { result } = renderHook(() => useSetFields())
    act(() => result.current({ section: "tables" }))
    expect(stored(NET.key).state.fields).toEqual({ section: "tables" })
    act(() => setFocusedFields({ section: "results" }))
    expect(stored(NET.key).state.fields).toEqual({})
  })
})
