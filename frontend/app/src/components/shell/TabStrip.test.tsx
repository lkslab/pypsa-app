/**
 * The run tab's strip label: no tooltip before the run resolves or once it has
 * failed to load, and no request at all when the server has runs switched off
 * (RunTab gates the very same fetch on `runsEnabled`).
 */
import { QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { AuthContext, type AuthState } from "@/stores/auth"
import { RUN, stubFetch, testQueryClient } from "@/test/query-harness"
import { useTabStore, type TabGroup } from "@/stores/tabs"
import { TabStrip } from "./TabStrip"

const RUN_ID = "33333333-3333-3333-3333-333333333333"
const TAB_KEY = `run:${RUN_ID}`

const GROUP: TabGroup = {
  id: "g1",
  activeKey: TAB_KEY,
  entries: [{ key: TAB_KEY, desc: { kind: "run", runId: RUN_ID }, state: {} }],
}

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unavailable",
  agentModels: [],
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

function renderStrip(runsEnabled: boolean) {
  const client = testQueryClient()
  render(
    <AuthContext.Provider value={{ ...AUTH, runsEnabled }}>
      <QueryClientProvider client={client}>
        <TabStrip group={GROUP} />
      </QueryClientProvider>
    </AuthContext.Provider>,
  )
}

describe("TabStrip run tab", () => {
  it("carries no tooltip while the run is loading, then the started time once it loads", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, started_at: "2026-01-01T00:00:00Z" })
    renderStrip(true)

    const tab = screen.getByRole("tab")
    expect(tab.querySelector("[title]")).toBeNull()

    await waitFor(() => expect(tab.querySelector("[title]")?.getAttribute("title")).toMatch(/^Started/))
  })

  it("carries no tooltip for a run that failed to load", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)
    renderStrip(true)

    await waitFor(() => expect(fetch.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}`)).toBe(true))
    expect(screen.getByRole("tab").querySelector("[title]")).toBeNull()
  })

  it("never fetches the run when runs are disabled on the server", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${RUN_ID}`, RUN)
    renderStrip(false)

    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(fetch.requests.some((r) => r.path === `/api/v1/runs/${RUN_ID}`)).toBe(false)
  })
})
