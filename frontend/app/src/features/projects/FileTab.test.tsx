/**
 * The file tab shows one file read-only: a session artifact from its endpoint,
 * a binary workdir file as a download offer rather than a fetch.
 */
import { render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { TabProvider } from "@/stores/tab-providers"
import { tabKey, useTabStore, type TabDescriptor, type TabEntry } from "@/stores/tabs"
import FileTab from "./FileTab"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const mount = (desc: TabDescriptor) => {
  const entry: TabEntry = { key: tabKey(desc), desc, state: {} }
  useTabStore.setState({
    activeProjectId: PROJECT_ID,
    projects: {
      [PROJECT_ID]: {
        groups: [{ id: "g1", entries: [entry], activeKey: entry.key }],
        focusedGroupId: "g1",
      },
    },
  })
  render(
    <MemoryRouter>
      <QueryClientProvider client={testQueryClient()}>
        <TabProvider groupId="g1" entry={entry} isFocused>
          <FileTab />
        </TabProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("FileTab", () => {
  it("shows a session artifact with line numbers", async () => {
    http.route("/api/v1/agent/sessions/s1/artifacts/report.md", {
      name: "report.md",
      content: "# Title\n\nbody",
    })
    mount({ kind: "file", path: "report.md", sessionId: "s1" })
    expect(await screen.findByText("# Title")).toBeTruthy()
    expect(screen.getByText("body")).toBeTruthy()
    expect(screen.getByText("3")).toBeTruthy()
    expect(screen.getByText(/session artifact/i)).toBeTruthy()
  })

  it("offers a download for a binary workdir file instead of fetching it", async () => {
    mount({ kind: "file", path: "results/networks/base.nc" })
    expect(await screen.findByText(/binary file/i)).toBeTruthy()
    const links = screen.getAllByRole("link", { name: /download/i })
    expect(links[0].getAttribute("href")).toBe(`/api/v1/projects/${PROJECT_ID}/workdir/results/networks/base.nc`)
    expect(http.requests.filter((r) => r.path.includes("/workdir/"))).toEqual([])
  })
})
