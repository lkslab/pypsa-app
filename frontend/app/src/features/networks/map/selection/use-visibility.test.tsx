/** The visibility toggles land on their URL fields, not in scratch. */
import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it } from "vitest"
import { TabProvider, useTabStore, type TabEntry } from "@/workspace"
import { useVisibility } from "./use-visibility"

const KEY = "network:n1"
const NET: TabEntry = {
  key: KEY,
  desc: { kind: "network", path: "n1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

const stored = () =>
  useTabStore.getState().projects.p1.groups[0].entries.find((e) => e.key === KEY)!

function Live({ children }: { children: ReactNode }) {
  const entry = useTabStore((s) => s.projects.p1.groups[0].entries.find((e) => e.key === KEY)!)
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.setState({
    projects: {
      p1: { groups: [{ id: "g1", entries: [NET], activeKey: KEY }], focusedGroupId: "g1" },
    },
    activeProjectId: "p1",
  })
})

describe("useVisibility", () => {
  it("toggles hidden layers and carriers through their URL fields", () => {
    const { result } = renderHook(() => useVisibility(), { wrapper: Live })
    act(() => result.current.toggleHiddenLayer("Link:H2"))
    act(() => result.current.toggleHiddenCarrier("gas"))
    expect(stored().state.fields).toEqual({ hidden: "Link%3AH2", hiddencarriers: "gas" })
    expect(stored().state.scratch).toEqual({})
    expect(result.current.hidden).toEqual(new Set(["Link:H2"]))
    expect(result.current.hiddenCarriers).toEqual(new Set(["gas"]))
    act(() => result.current.toggleHiddenLayer("Link:H2"))
    expect(stored().state.fields).toEqual({ hiddencarriers: "gas" })
  })
})
