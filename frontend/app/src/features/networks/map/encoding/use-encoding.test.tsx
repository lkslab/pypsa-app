import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it } from "vitest"
import { TabProvider, useTabStore } from "@/workspace"
import type { TabEntry } from "@/workspace"
import { useEncoding } from "./use-encoding"

const KEY = "network:n1"
const entry: TabEntry = {
  key: KEY,
  desc: { kind: "network", path: "n1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

function Live({ children }: { children: ReactNode }) {
  const live = useTabStore((s) => s.projects.p1.groups[0].entries[0])
  return (
    <TabProvider groupId="g1" entry={live} isFocused>
      {children}
    </TabProvider>
  )
}

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.setState({
    projects: {
      p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
    },
    activeProjectId: "p1",
  })
})

describe("useEncoding", () => {
  it("reads the table defaults with nothing stored", () => {
    const { result } = renderHook(() => useEncoding(undefined), { wrapper: Live })
    expect(result.current.pie).toBe(true)
    expect(result.current.split).toBe(false)
    expect(result.current.scale).toBe(1)
  })

  it("falls back to 1 for a junk or zero stored scale", () => {
    const { result } = renderHook(() => useEncoding(undefined), { wrapper: Live })
    for (const junk of ["abc", "0"]) {
      act(() => useTabStore.getState().setFields("g1", KEY, { scale: junk }))
      expect(result.current.scale).toBe(1)
    }
  })

  it("reads an engine colormap from the field and falls back to viridis for a stale or junk one", () => {
    const { result } = renderHook(() => useEncoding(undefined), { wrapper: Live })
    act(() =>
      useTabStore.getState().setFields("g1", KEY, { buscmap: "inferno", branchcmap: "cividis" }),
    )
    expect(result.current.busColormap).toBe("inferno")
    expect(result.current.branchColormap).toBe("viridis")
  })

  it("writes pie off as 0 and pie on by clearing the field", () => {
    const { result } = renderHook(() => useEncoding(undefined), { wrapper: Live })
    const fields = () => useTabStore.getState().projects.p1.groups[0].entries[0].state.fields
    act(() => result.current.onPie(false))
    expect(fields().pie).toBe("0")
    expect(result.current.pie).toBe(false)
    act(() => result.current.onPie(true))
    expect(fields().pie).toBeUndefined()
    expect(result.current.pie).toBe(true)
  })
})
