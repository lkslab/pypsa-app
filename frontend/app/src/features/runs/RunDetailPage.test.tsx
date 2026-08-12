/**
 * The run page decides what a viewer is allowed to do with someone else's run,
 * and the server will refuse anything it gets wrong. The branches that matter —
 * runs switched off, a run you do not own, a run that has already finished —
 * are all invisible to tsc, so they are rendered here.
 */
import type { ReactNode } from "react"
import { act, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AuthProvider } from "@/stores/auth"
import { useDialogStore } from "@/stores/dialogs"
import { TabProvider } from "@/stores/tab-context"
import { openTab, useTabStore, type TabEntry } from "@/stores/tabs"
import { recordInvalidations, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import RunDetailPage from "./RunDetailPage"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
// The logs tab opens an EventSource, which jsdom does not implement.
vi.stubGlobal(
  "EventSource",
  class {
    close() {}
    addEventListener() {}
    removeEventListener() {}
  },
)

const RUN_ID = "11111111-1111-1111-1111-111111111111"

const run = (overrides: Record<string, unknown> = {}) => ({
  job_id: RUN_ID,
  workflow: "pypsa-eur",
  status: "RUNNING",
  visibility: "private",
  created_at: "2026-01-01T00:00:00Z",
  git_ref: "main",
  git_sha: "abcdef1234",
  backend: { id: "b1", name: "cluster" },
  owner: { username: "alice" },
  networks: [],
  jobs_finished: 1,
  total_job_count: 4,
  ...overrides,
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useDialogStore.setState({ open: null })
  openTab({ kind: "run", runId: RUN_ID })
})

/** Mirrors EditorGroup: the page reads its run id from the tab it is rendered in. */
function InTab({ children }: { children: ReactNode }) {
  const group = useTabStore((s) => s.groups[0]!)
  const entry = group.entries.find((e) => e.key === group.activeKey) as TabEntry | undefined
  if (!entry) return null
  return (
    <TabProvider groupId={group.id} entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}

/** Signs in as `username`, with the deployment's runs flag as given. */
const setup = ({
  username = "alice",
  runsEnabled = true,
  permissions = [] as string[],
  runOverrides = {},
  runMissing = false,
} = {}) => {
  http.route("/api/v1/version/", { version: "1.0.0", demo_mode: false, runs_enabled: runsEnabled })
  http.route("/api/v1/auth/me", { username, role: "user", permissions })
  if (runMissing) {
    http.route(`/api/v1/runs/${RUN_ID}`, { detail: "Run not found" }, 404)
  } else {
    http.route(`/api/v1/runs/${RUN_ID}`, run(runOverrides))
  }
  http.route(`/api/v1/runs/${RUN_ID}/workflow`, { rules: [] })
  http.route(`/api/v1/runs/${RUN_ID}/outputs`, [])

  const client = testQueryClient()
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <AuthProvider>
        <InTab>
          <RunDetailPage />
        </InTab>
      </AuthProvider>
    </Wrapper>,
  )
  return client
}

describe("RunDetailPage", () => {
  it("says so when the server has runs switched off", async () => {
    setup({ runsEnabled: false })
    expect(await screen.findByText(/runs are not enabled/i)).toBeInTheDocument()
    // And asks for nothing about the run it will not show.
    expect(http.requests.some((r) => r.path.includes(RUN_ID))).toBe(false)
  })

  it("shows the run once it loads", async () => {
    setup()
    expect(await screen.findByText("pypsa-eur")).toBeInTheDocument()
    expect(screen.getByText(/cluster/)).toBeInTheDocument()
  })

  it("offers cancel and delete to the owner of a running run", async () => {
    setup()
    expect(await screen.findByRole("button", { name: /cancel/i })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /delete/i })).toBeInTheDocument()
  })

  it("drops cancel once the run has finished, keeping delete", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    expect(await screen.findByRole("button", { name: /delete/i })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
  })

  it("offers neither to someone who does not own the run", async () => {
    setup({ username: "bob" })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /cancel/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument()
  })

  it("shows a non-owner the visibility as text rather than a toggle", async () => {
    setup({ username: "bob" })
    await screen.findByText("pypsa-eur")
    expect(screen.queryByRole("button", { name: /private/i })).not.toBeInTheDocument()
    expect(screen.getByText("private")).toBeInTheDocument()
  })

  it("lets an admin act on a run they do not own", async () => {
    setup({
      username: "bob",
      permissions: ["networks:manage_all", "runs:manage_all"],
    })
    expect(await screen.findByRole("button", { name: /delete/i })).toBeInTheDocument()
  })

  it("offers to close the tab of a run that is gone, instead of spinning", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runMissing: true })
    expect(await screen.findByText(/this run is unavailable/i)).toBeInTheDocument()
    expect(screen.getByText("Run not found")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /close tab/i }))
    const entries = useTabStore.getState().groups.flatMap((g) => g.entries)
    expect(entries.some((e) => e.desc.kind === "run")).toBe(false)
  })

  it("refreshes workflow and outputs once when the run finishes", async () => {
    const client = setup()
    await screen.findByText("pypsa-eur")
    const seen = recordInvalidations(client)
    act(() => {
      client.setQueryData(["run", RUN_ID], run({ status: "COMPLETED" }))
    })
    await waitFor(() => {
      expect(seen).toContainEqual(["run-workflow", RUN_ID])
      expect(seen).toContainEqual(["run-outputs", RUN_ID])
    })
  })

  it("asks before making a private run public", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /private/i }))

    // Exposing a run to everyone on the server is not a one-click action.
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "publishRun",
      id: RUN_ID,
      label: "pypsa-eur",
    })
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("makes a public run private without asking", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup({ runOverrides: { visibility: "public" } })
    await screen.findByText("pypsa-eur")
    await userEvent.click(screen.getByRole("button", { name: /public/i }))

    await waitFor(() => {
      const patch = http.requests.find((r) => r.method === "PATCH")
      expect(patch?.body).toMatchObject({ visibility: "private" })
    })
    expect(useDialogStore.getState().open).toBeNull()
  })
})
