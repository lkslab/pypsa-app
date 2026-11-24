/**
 * The unseen layer over the board query: one watcher per open network or run tab feeds the
 * attention store, and the board section's mount registration is what counts as on screen.
 */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { fixture } from "@/features/charts/compilers/test-fixtures"
import { boardKeys, networkKeys } from "@/lib/api/queries"
import { resetAttention, useAttention } from "@/workspace/attention"
import type { Board } from "@/lib/api/types"
import { NETWORK_ENTRY, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import {
  TabPage,
  TabProvider,
  TabWatchers,
  tabKey,
  useTabStore,
  useUnseen,
  type TabDescriptor,
  type TabEntry,
  type TabKind,
} from "@/workspace"

const PATH = NETWORK_ENTRY.path
const DESC: TabDescriptor = { kind: "network", path: PATH, projectId: "p1" }
const KEY = tabKey(DESC)
const LIST = "/api/v1/projects/p1/networks"
const BOARD = "/api/v1/projects/p1/boards/network"

const board = (ids: string[], version = "v1"): Board => ({
  scope_kind: "network",
  scope_id: PATH,
  name: "base",
  version,
  figures: ids.map((id) => ({
    entry_id: id,
    slug: null,
    title: id,
    gist: "",
    origin: "catalogue",
    definition: fixture("statistics.bar").definition,
  })),
  hidden: [],
  skipped: [],
})

const entryOf = (section: string): TabEntry => ({
  key: KEY,
  desc: DESC,
  state: { fields: { section }, scratch: {} },
})

const FAKE_KIND = {
  sections: [
    {
      id: "results",
      label: "Results",
      unseenLabel: "New results",
      fields: [],
      component: () => null,
    },
    { id: "map", label: "Map", fields: [], component: () => null },
  ],
  defaultSection: () => "results",
} as unknown as TabKind<TabDescriptor, string>

function Flags() {
  return <p data-testid="flags">{useUnseen(KEY).join(",")}</p>
}

const open = (...keys: TabDescriptor[]) =>
  useTabStore.setState({
    projects: {
      p1: {
        groups: [
          {
            id: "g1",
            entries: keys.map((desc) => ({
              key: tabKey(desc),
              desc,
              state: { fields: {}, scratch: {} },
            })),
            activeKey: null,
          },
        ],
        focusedGroupId: "g1",
      },
    },
    activeProjectId: "p1",
  })

let http: FetchStub
let ids: string[]
let version: string

function setup(pane?: string) {
  const ui = (
    <>
      <TabWatchers />
      <Flags />
      {pane && (
        <TabProvider groupId="g1" entry={entryOf(pane)} isFocused={false}>
          <TabPage kind={FAKE_KIND} entity="x" />
        </TabProvider>
      )}
    </>
  )
  return renderApp(ui, { stub: http })
}

const flags = () => document.querySelector("[data-testid=flags]")!.textContent
const refetch = (client: { invalidateQueries: (o: { queryKey: unknown[] }) => Promise<void> }) =>
  act(() => client.invalidateQueries({ queryKey: boardKeys.all("p1") }))

beforeEach(() => {
  resetAttention()
  useTabStore.setState(useTabStore.getInitialState())
  ids = ["e1"]
  version = "v1"
  http = stubFetch()
  http.route(LIST, () => ({ data: [{ ...NETWORK_ENTRY, version }] }))
  http.route(BOARD, () => board(ids, version))
  http.route("/api/v1/projects/p1/boards/compare", () => ({
    ...board([]),
    scope_kind: "compare",
    scope_id: "r1",
  }))
  open(DESC)
})

describe("board watchers", () => {
  it("does not flag the first fetch, flags a new id while the tab is off screen", async () => {
    const { client } = setup("map")
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    expect(flags()).toBe("")
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))
  })

  it("flags an inactive tab with no pane at all", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))
  })

  it("does not flag while the Results section is on screen", async () => {
    const { client } = setup("results")
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("")
  })

  it("does not flag a re-convert under a new version with the same ids", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    version = "v2"
    await act(() => client.invalidateQueries({ queryKey: networkKeys.list("p1") }))
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v2"))).toBeDefined(),
    )
    expect(flags()).toBe("")
  })

  it("drops the flag of a closed tab and starts a fresh baseline on reopen", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))

    act(() => useTabStore.getState().close("g1", KEY))
    await waitFor(() => expect(flags()).toBe(""))

    ids = ["e1", "e2", "e3"]
    act(() => open(DESC))
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("")
  })

  it("keeps the flag of a tab in project A across a switch to project B and back", async () => {
    const { client } = setup()
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "network", PATH, "v1"))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(flags()).toBe("results"))

    act(() => useTabStore.getState().setActiveProject("p2"))
    act(() => useTabStore.getState().setActiveProject("p1"))
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(flags()).toBe("results")
  })
})

describe("run board watcher", () => {
  it("flags Compare on a new compare entry while the section is off screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/run", () => ({
      ...board([]),
      scope_kind: "run",
      scope_id: "r1",
    }))
    http.route("/api/v1/projects/p1/boards/compare", () => ({
      ...board(ids),
      scope_kind: "compare",
      scope_id: "r1",
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "compare", "r1", null))).toBeDefined(),
    )
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[runKey]).toEqual(["compare"]))
  })

  it("flags Inputs on a new entry id while the section is off screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/run", () => ({
      ...board(ids),
      scope_kind: "run",
      scope_id: "r1",
    }))
    open(run)
    const { client } = renderApp(<TabWatchers />, { stub: http })
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "run", "r1", null))).toBeDefined(),
    )
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(useAttention.getState().unseen[runKey]).toEqual(["inputs"]))
  })

  it("does not flag Inputs while the section is on screen", async () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    const runKey = tabKey(run)
    http.route("/api/v1/projects/p1/boards/run", () => ({
      ...board(ids),
      scope_kind: "run",
      scope_id: "r1",
    }))
    open(run)
    const inputsKind = {
      sections: [
        {
          id: "inputs",
          label: "Inputs",
          unseenLabel: "New inputs",
          fields: [],
          component: () => null,
        },
      ],
      defaultSection: () => "inputs",
    } as unknown as TabKind<TabDescriptor, string>
    const entry: TabEntry = {
      key: runKey,
      desc: run,
      state: { fields: { section: "inputs" }, scratch: {} },
    }
    const { client } = renderApp(
      <>
        <TabWatchers />
        <TabProvider groupId="g1" entry={entry} isFocused={false}>
          <TabPage kind={inputsKind} entity="x" />
        </TabProvider>
      </>,
      { stub: http },
    )
    await waitFor(() =>
      expect(client.getQueryData(boardKeys.board("p1", "run", "r1", null))).toBeDefined(),
    )
    ids = ["e1", "e2"]
    await refetch(client)
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(useAttention.getState().unseen[runKey] ?? []).toEqual([])
  })
})
