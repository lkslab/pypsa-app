/**
 * The tab strip's news on a network tab (lkslab/pypsa-app#495): a glow on the
 * tab, a dot and a status label, from the unseen store, fed by the board watch
 * each mounted network tab runs, which flags a hidden tab whose board grew and
 * leaves a visible one alone.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import type { BoardEntry } from "@/lib/api/client"
import { keys } from "@/lib/api/queries"
import { useTabStore, type TabGroup } from "@/stores/tabs"
import { isUnseenKey, markUnseen, useUnseenStore } from "@/stores/unseen"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { TabStrip } from "./TabStrip"

const PATH = "results/networks/base.record"
const OTHER = "results/networks/other.record"
const KEY = `network:${PATH}`
const BOARD_PATH = "/api/v1/projects/p1/board"

const entry = (id: string): BoardEntry => ({
  id,
  project_id: "p1",
  scope_kind: "network",
  scope_id: PATH,
  position: 0,
  definition: { source: "statistics", form: "bar", query: {}, networks: [PATH] },
  fingerprint: id,
  slug: null,
  title: id,
  gist: "",
  origin: "asked",
  message_id: null,
  version_drawn: "v1",
  sent_to_report_at: null,
  created_at: "2026-10-23T10:00:00Z",
  directive: "::chart{}",
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useUnseenStore.setState({ keys: {}, baseline: {} })
})

function mount(activeKey: string, client: QueryClient = testQueryClient()) {
  const group: TabGroup = {
    id: "g1",
    entries: [
      { key: KEY, desc: { kind: "network", path: PATH }, state: {} },
      { key: `network:${OTHER}`, desc: { kind: "network", path: OTHER }, state: {} },
    ],
    activeKey,
  }
  useTabStore.setState({ activeProjectId: "p1", projects: { p1: { groups: [group], focusedGroupId: "g1" } } })
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <TabStrip group={group} />
    </Wrapper>,
  )
  return client
}

const boardFetches = () => http.requests.filter((r) => r.path === BOARD_PATH && r.url.includes(encodeURIComponent(PATH)))

describe("TabStrip board news", () => {
  it("glows a tab the unseen store flags, with a status label, and none otherwise", async () => {
    http.route(BOARD_PATH, [])
    markUnseen(KEY)
    mount(`network:${OTHER}`)

    const status = await screen.findByRole("status", { name: "New results" })
    expect(screen.getAllByRole("status")).toHaveLength(1)
    expect(screen.queryByText("new")).not.toBeInTheDocument()
    const tab = status.closest('[role="tab"]')
    expect(tab).toHaveClass("shadow-tab-new", "text-warning")
    expect(tab).not.toHaveClass("shadow-tab-active")
    const other = screen.getAllByRole("tab").find((t) => t !== tab)
    expect(other).not.toHaveClass("shadow-tab-new")
  })

  it("shows the glow in place of the active rule on a flagged active tab", async () => {
    http.route(BOARD_PATH, [])
    markUnseen(KEY)
    mount(KEY)

    const status = await screen.findByRole("status", { name: "New results" })
    const tab = status.closest('[role="tab"]')
    expect(tab).toHaveAttribute("aria-selected", "true")
    expect(tab).toHaveClass("shadow-tab-new")
    expect(tab).not.toHaveClass("shadow-tab-active")
  })

  it("watches each mounted network tab's board by its path", async () => {
    http.route(BOARD_PATH, [])
    mount(`network:${OTHER}`)
    await waitFor(() => expect(boardFetches()).toHaveLength(1))
    expect(http.requests.filter((r) => r.path === BOARD_PATH)).toHaveLength(2)
  })

  it("flags a hidden tab whose board gains an entry after the first fetch, not on the first fetch", async () => {
    http.route(BOARD_PATH, [entry("e1")])
    const client = mount(`network:${OTHER}`)
    await waitFor(() => expect(boardFetches()).toHaveLength(1))
    expect(isUnseenKey(KEY)).toBe(false)
    expect(screen.queryByRole("status")).not.toBeInTheDocument()

    http.route(BOARD_PATH, [entry("e1"), entry("e2")])
    await act(async () => {
      await client.invalidateQueries({ queryKey: keys.board("p1", { kind: "network", id: PATH }) })
    })

    expect(await screen.findByRole("status", { name: "New results" })).toBeInTheDocument()
  })

  it("leaves a visible tab unflagged when its board grows", async () => {
    http.route(BOARD_PATH, [entry("e1")])
    const client = mount(KEY)
    await waitFor(() => expect(boardFetches()).toHaveLength(1))

    http.route(BOARD_PATH, [entry("e1"), entry("e2")])
    await act(async () => {
      await client.invalidateQueries({ queryKey: keys.board("p1", { kind: "network", id: PATH }) })
    })
    await waitFor(() => expect(boardFetches()).toHaveLength(2))

    expect(isUnseenKey(KEY)).toBe(false)
    expect(screen.queryByRole("status")).not.toBeInTheDocument()
  })
})
