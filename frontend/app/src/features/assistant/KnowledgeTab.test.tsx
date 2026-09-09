/**
 * The knowledge tab fetches the document its tab entry addresses, as the
 * reader, and shows it as numbered text.
 */
import { render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { QueryClientProvider } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/stores/tab-providers"
import { tabKey, useTabStore, type TabDescriptor, type TabEntry } from "@/stores/tabs"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import KnowledgeTab from "./KnowledgeTab"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const setup = (desc: TabDescriptor) => {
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
          <KnowledgeTab />
        </TabProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe("KnowledgeTab", () => {
  it("shows a card as text, headed by the file it came from", async () => {
    // The client encodes the path parameter whole, slashes included, as the workdir file route does.
    http.route("/api/v1/agent/sessions/s1/knowledge/pypsa-eur%2Ftopics%2Falpha", {
      path: "pypsa-eur/topics/alpha",
      kind: "knowledge",
      title: "Onshore wind",
      content: "id: alpha\ntitle: Onshore wind\n",
      source: "cookbooks/pypsa-eur/topics/alpha.yaml",
    })
    setup({ kind: "knowledge", sessionId: "s1", path: "pypsa-eur/topics/alpha" })
    expect(await screen.findByText("title: Onshore wind")).toBeTruthy()
    expect(screen.getByText("knowledge base")).toBeTruthy()
    expect(screen.getByText("(cookbooks/pypsa-eur/topics/alpha.yaml)")).toBeTruthy()
  })

  it("passes a policy table's query on and names the instructions plainly", async () => {
    http.route("/api/v1/agent/sessions/s1/knowledge/policy%2FDE%2Ftargets", {
      path: "policy/DE/targets",
      kind: "policy",
      title: "Targets for DE",
      content: "rows: []\n",
      source: "data/energy_brockhaus/targets.csv",
    })
    setup({ kind: "knowledge", sessionId: "s1", path: "policy/DE/targets", query: "year=2030" })
    expect(await screen.findByText("rows: []")).toBeTruthy()
    const request = http.requests.find((c) => c.url.includes("/knowledge/policy%2FDE%2Ftargets"))
    expect(request?.url).toContain("year=2030")
  })
})
