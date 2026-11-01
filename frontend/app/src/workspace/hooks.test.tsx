import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { setFocusedFields, useDescriptor, useProjectId, useScratch, useSetFields, useTabField } from "./hooks"
import { useTabStore } from "./store"
import { TabProvider } from "./TabProvider"
import type { TabEntry } from "./types"

const NET: TabEntry = { key: "network:n1", desc: { kind: "network", path: "n1", projectId: "p1" }, state: { fields: {}, scratch: {} } }
const RUN: TabEntry = { key: "run:r1", desc: { kind: "run", runId: "r1", projectId: "p1" }, state: { fields: {}, scratch: {} } }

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
    expect(result.current).toEqual(["map", "1"])
  })

  it("writes the field and deletes the key again when set to the default", () => {
    const { result } = renderHook(() => useTabField("pie"), { wrapper: inTab(NET.key) })
    act(() => result.current[1]("0"))
    expect(result.current[0]).toBe("0")
    expect(stored(NET.key).state.fields).toEqual({ pie: "0" })
    act(() => result.current[1]("1"))
    expect(result.current[0]).toBe("1")
    expect(stored(NET.key).state.fields).toEqual({})
  })

  it("throws for a field the tab's kind does not declare", () => {
    const quiet = () => {}
    const spy = vi.spyOn(console, "error").mockImplementation(quiet)
    expect(() => renderHook(() => useTabField("pie"), { wrapper: inTab(RUN.key) })).toThrow(/declares no field "pie"/)
    spy.mockRestore()
  })
})

describe("useScratch", () => {
  it("merges patches into the slot and keeps slots apart", () => {
    const { result } = renderHook(
      () => ({
        a: useScratch("a", { x: 1, y: 2 }),
        b: useScratch("b", { x: 10 }),
      }),
      { wrapper: inTab(NET.key) },
    )
    expect(result.current.a[0]).toEqual({ x: 1, y: 2 })
    act(() => result.current.a[1]({ x: 5 }))
    act(() => result.current.a[1]({ y: 6 }))
    expect(result.current.a[0]).toEqual({ x: 5, y: 6 })
    expect(result.current.b[0]).toEqual({ x: 10 })
    expect(stored(NET.key).state.scratch).toEqual({ a: { x: 5, y: 6 } })
  })

  it("lands two patches made in one event, through a stable setter", () => {
    const { result } = renderHook(() => useScratch("a", { x: 1, y: 2 }), { wrapper: inTab(NET.key) })
    const setter = result.current[1]
    act(() => {
      setter({ x: 5 })
      setter({ y: 6 })
    })
    expect(result.current[0]).toEqual({ x: 5, y: 6 })
    expect(result.current[1]).toBe(setter)
  })

  it("lands two nested updater writes made in one act", () => {
    type Slot = Record<string, { a?: number; b?: number }>
    const { result } = renderHook(() => useScratch("t", {} as Slot), { wrapper: inTab(NET.key) })
    act(() => {
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, a: 1 } }))
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, b: 2 } }))
    })
    expect(result.current[0]).toEqual({ k: { a: 1, b: 2 } })
    expect(stored(NET.key).state.scratch).toEqual({ t: { k: { a: 1, b: 2 } } })
  })
})

describe("useDescriptor", () => {
  it("narrows to the tab's kind", () => {
    const { result } = renderHook(() => useDescriptor("network"), { wrapper: inTab(NET.key) })
    expect(result.current.path).toBe("n1")
  })

  it("throws on a kind mismatch", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => renderHook(() => useDescriptor("report"), { wrapper: inTab(NET.key) })).toThrow(/Expected a report/)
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
    act(() => result.current({ section: "logs" }))
    expect(stored(RUN.key).state.fields).toEqual({ section: "logs" })
    expect(stored(NET.key).state.fields).toEqual({})
  })

  it("falls back to the focused tab outside a provider", () => {
    const { result } = renderHook(() => useSetFields())
    act(() => result.current({ section: "tables" }))
    expect(stored(NET.key).state.fields).toEqual({ section: "tables" })
    act(() => setFocusedFields({ section: "map" }))
    expect(stored(NET.key).state.fields).toEqual({})
  })
})
