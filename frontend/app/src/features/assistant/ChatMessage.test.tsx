/**
 * How a single turn renders each part kind. The chip's own status logic lives
 * in RunChip.test; here we only assert the parts reach the right renderer.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart, NetworkResponse, ReportResponse } from "@/lib/api/client"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { LIST_META, RUN, stubClipboard, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { PlotDataProvider } from "@/features/reports"
import { ChatMessage } from "./ChatMessage"
import type { TurnView } from "./turn"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unavailable",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

// A plot or custom-figure part renders through ChatChart, which mounts an
// EChart. Stand in for the real module the same way EChart.test.tsx does,
// since jsdom cannot render one.
vi.mock("echarts", () => ({
  init: vi.fn(() => ({ setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn(), dispatchAction: vi.fn() })),
}))
vi.mock("echarts/theme/dark", () => ({}))

const RUN_ID = "33333333-3333-3333-3333-333333333333"

function assistantTurn(parts: MessagePart[]): TurnView {
  return { id: "m1", sessionId: "s1", role: "assistant", parts, status: "complete" }
}

function renderTurn(view: TurnView) {
  return render(
    <PlotDataProvider>
      <ChatMessage view={view} />
    </PlotDataProvider>,
    { wrapper: wrapper(testQueryClient()) },
  )
}

function eventTurn(parts: MessagePart[]): TurnView {
  return { id: "e2", sessionId: "s1", role: "event", status: "complete", parts }
}

let restoreClipboard: (() => void) | undefined

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
  useWorkspaceLayout.setState({ subagentSessions: {} })
})

afterEach(() => {
  vi.unstubAllGlobals()
  restoreClipboard?.()
  restoreClipboard = undefined
})

describe("ChatMessage parts", () => {
  it("renders nothing for an unknown part type", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "mystery" } as unknown as MessagePart]))

    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("renders a change-card part with file rows and no link", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "change-card",
          files: [
            { path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 },
            { path: "scripts/build.py", status: "added", additions: 12, deletions: 0 },
          ],
          from_tree: "aaa",
          to_tree: "bbb",
        },
      ]),
    )

    expect(screen.getByText("config/config.yaml")).toBeInTheDocument()
    expect(screen.getByText("scripts/build.py")).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  const FIGURE_SRC = "/api/v1/agent/sessions/s1/figures/abc123.png"

  it("renders an image figure part with its name as the frame title and its caption below the image", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "figure",
          figure_id: "abc123.png",
          name: "Capacity chart",
          caption: "Installed capacity by carrier",
          media_type: "image/png",
        },
      ]),
    )

    const img = screen.getByRole("img", { name: "Capacity chart" })
    expect(img).toHaveAttribute("src", FIGURE_SRC)
    expect(screen.getByText("Capacity chart")).toBeInTheDocument()
    expect(screen.getByText("Installed capacity by carrier")).toBeInTheDocument()
  })

  it("renders the image with no border class", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "figure",
          figure_id: "abc123.png",
          name: "Capacity chart",
          caption: "",
          media_type: "image/png",
        },
      ]),
    )

    const img = screen.getByRole("img", { name: "Capacity chart" })
    expect(img.className).not.toMatch(/\bborder\b/)
    expect(img).toHaveClass("max-w-full")
  })

  it("offers an Open link to the full-size figure that opens in a new tab", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "figure",
          figure_id: "abc123.png",
          name: "Capacity chart",
          caption: "",
          media_type: "image/png",
        },
      ]),
    )

    const open = screen.getByRole("link", { name: "Open" })
    expect(open).toHaveAttribute("href", FIGURE_SRC)
    expect(open).toHaveAttribute("target", "_blank")

    const download = screen.getByRole("link", { name: "Download" })
    expect(download).toHaveAttribute("href", FIGURE_SRC)
    expect(download).toHaveAttribute("download")
  })

  it("renders a non-image figure part in a sandboxed frame", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "figure",
          figure_id: "def456.html",
          name: "Interactive map",
          caption: "",
          media_type: "text/html",
        },
      ]),
    )

    const frame = document.querySelector("iframe")
    expect(frame).toHaveAttribute("src", "/api/v1/agent/sessions/s1/figures/def456.html")
    expect(frame).toHaveAttribute("sandbox", "allow-scripts")
    expect(screen.queryByRole("img")).not.toBeInTheDocument()
  })

  const NETWORK_ID = "44444444-4444-4444-4444-444444444444"

  it("renders a plot part as a chart from the batch response and copies its directive", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/plots/batch", {
      results: {
        "0": {
          ok: {
            kind: "capacity",
            network_id: NETWORK_ID,
            chart: "bar",
            params: {},
            option: { series: [{ type: "bar", name: "Gas", data: [1] }] },
            frame: { columns: ["a"], rows: [[1]] },
            frame_defaults: { title: "capacity default title", subtitle: null, unit: "MW" },
          },
        },
      },
    })
    fetch.route(`/api/v1/networks/${NETWORK_ID}`, {
      id: NETWORK_ID,
      filename: "base.nc",
      name: "Base case",
      created_at: "2026-01-01T00:00:00Z",
      project_id: "p1",
      effective_role: "editor",
      record_missing: false,
    })
    fetch.route(`/api/v1/networks/${NETWORK_ID}/components/Carrier`, {
      columns: [],
      component: "Carrier",
      data: [],
      dtypes: {},
      index: [],
      limit: 500,
      offset: 0,
      total: 0,
    })
    const user = userEvent.setup()
    renderTurn(
      assistantTurn([
        {
          type: "plot",
          kind: "capacity",
          network_id: NETWORK_ID,
          params: {},
          directive: "::plot{kind=capacity network=base}",
        },
      ]),
    )

    expect(await screen.findByText("capacity default title")).toBeInTheDocument()
    // Stubbed only now: `userEvent.setup()` installs its own clipboard stub on
    // first use, which would otherwise clobber this one.
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore
    await user.click(screen.getByRole("button", { name: "Copy directive" }))
    expect(writeText).toHaveBeenCalledWith("::plot{kind=capacity network=base}")
  })

  it("renders a custom-figure part as the project figure bundle", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/projects/p1/figures/fig1/figure.json", {
      version: 1,
      option: { series: [{ type: "bar", name: "Gas", data: [1, 2] }] },
      datasets: {},
    })
    fetch.route("/api/v1/projects/p1/figures/fig1/meta.json", {
      title: "Custom bundle",
      networks: "custom",
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    renderTurn(
      assistantTurn([
        {
          type: "custom-figure",
          figure_id: "fig1",
          project_id: "p1",
          title: "Custom bundle",
          directive: "::figure{id=fig1 project=p1}",
        },
      ]),
    )

    expect(await screen.findByText("Custom bundle")).toBeInTheDocument()
    await waitFor(() =>
      expect(fetch.requests.some((r) => r.path === "/api/v1/projects/p1/figures/fig1/figure.json")).toBe(
        true,
      ),
    )
  })

  it("renders a change-card part as plain text without an active project", () => {
    useTabStore.setState({ projects: {}, activeProjectId: undefined })
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "change-card",
          files: [{ path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 }],
          from_tree: "aaa",
          to_tree: "bbb",
        },
      ]),
    )

    expect(screen.getByText("config/config.yaml")).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })
})

describe("reasoning part", () => {
  const reasoningTurn = (status: TurnView["status"]): TurnView => ({
    id: "m1",
    sessionId: "s1",
    role: "assistant",
    status,
    parts: [
      { type: "reasoning", content: "Considering the network topology" },
    ] as unknown as MessagePart[],
  })

  it("opens the block while the turn is streaming", () => {
    stubFetch()
    renderTurn(reasoningTurn("streaming"))

    expect(screen.getByText("Considering the network topology")).toBeInTheDocument()
  })

  it("folds the block away once the turn is complete", () => {
    stubFetch()
    renderTurn(reasoningTurn("complete"))

    expect(screen.getByText(/thought for/i)).toBeInTheDocument()
    expect(screen.queryByText("Considering the network topology")).not.toBeInTheDocument()
  })
})

describe("event-role message", () => {
  const eventTurn: TurnView = {
    id: "e1",
    sessionId: "s1",
    role: "event",
    status: "complete",
    parts: [
      {
        type: "text",
        text: "Run pypsa-eur finished with status FAILED (exit code 127).\nImported networks: none\n\nRecent logs:\nboom: traceback line",
      },
      { type: "run-ref", run_id: RUN_ID, name: "cfg.yaml" },
    ],
  }

  it("shows no text line at all when a run-ref is present, only the chip", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "FAILED" })
    renderTurn(eventTurn)

    expect(screen.queryByText(/finished with status FAILED/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Recent logs/)).not.toBeInTheDocument()
    expect(screen.queryByText(/boom: traceback/)).not.toBeInTheDocument()
    expect(await screen.findByRole("link", { name: /cfg\.yaml/ })).toBeInTheDocument()
  })

  it("does not render as a user or assistant message bubble", () => {
    stubFetch()
    const { container } = renderTurn(eventTurn)
    expect(container.querySelector('[data-from="user"]')).toBeNull()
    expect(container.querySelector('[data-slot="ai-message"]')).toBeNull()
  })
})

describe("ChatMessage tool strip with subagents", () => {
  it("groups a subagent's calls under the call that dispatched it, counted once", async () => {
    renderTurn({
      ...assistantTurn([
        { type: "tool-call", id: "p1", name: "plot", args: { request: "fleet map" }, summary: "ok" },
        {
          type: "tool-call",
          id: "n1",
          name: "render_card",
          args: { plot_id: "network_map" },
          summary: "ok",
          agent: "plotter",
          parent_id: "p1",
        },
        { type: "text", text: "Here is the figure." },
      ]),
      status: "streaming",
    })
    // The list is folded until opened, whatever the turn's status.
    await userEvent.setup().click(screen.getByText("Tools used (2)"))
    const entries = document.querySelectorAll('[data-slot="ai-tool-entry"]')
    expect(entries).toHaveLength(2)
    expect(entries[1].getAttribute("data-agent")).toBe("plotter")
    expect(entries[1].className).toContain("pl-5")
    expect(screen.getAllByText("render_card")).toHaveLength(1)
  })

  const scoped = (summary: string): MessagePart[] => [
    { type: "tool-call", id: "s1", name: "scope_question", args: { question: "storage?" }, summary },
    {
      type: "tool-call",
      id: "n1",
      name: "get_topic_card",
      args: { topic_id: "storage-dispatch" },
      summary,
      agent: "scoper",
      parent_id: "s1",
    },
  ]

  it("tags the header with the dispatched subagent, and the tag unfolds the tool list", async () => {
    renderTurn(assistantTurn([...scoped("ok"), { type: "text", text: "Storage is covered." }]))
    const tag = screen.getByTitle("The assistant dispatched the Scoper subagent. Show its calls.")
    expect(tag.textContent).toContain("dispatched Scoper")
    expect(tag.getAttribute("data-state")).toBe("done")
    expect(document.querySelectorAll('[data-slot="ai-tool-entry"]')).toHaveLength(0)

    await userEvent.setup().click(tag)

    const entries = document.querySelectorAll('[data-slot="ai-tool-entry"]')
    expect(entries).toHaveLength(2)
    expect(entries[1].getAttribute("data-agent")).toBe("scoper")
    expect(entries[1].textContent).toContain("Scoper")
    expect(entries[0].textContent).toContain("→ Scoper")
  })

  it("spins the tag while the dispatch is still running", () => {
    renderTurn({ ...assistantTurn(scoped("")), status: "streaming" })
    const tag = document.querySelector('[data-slot="ai-dispatch-tag"]')
    expect(tag?.getAttribute("data-state")).toBe("running")
  })

  it("shows one tag per subagent however often it was dispatched, none without a dispatch", () => {
    renderTurn(
      assistantTurn([
        ...scoped("ok"),
        { type: "tool-call", id: "s2", name: "scope_question", args: { question: "wind?" }, summary: "ok" },
      ]),
    )
    expect(document.querySelectorAll('[data-slot="ai-dispatch-tag"]')).toHaveLength(1)

    renderTurn(assistantTurn([{ type: "tool-call", id: "r1", name: "read_file", args: { path: "a" }, summary: "ok" }]))
    expect(document.querySelectorAll('[data-slot="ai-dispatch-tag"]')).toHaveLength(1)
  })
})

describe("subagent-ref chip", () => {
  const subagentRef = (error: string | null, sessionId = "child-1"): MessagePart =>
    ({
      type: "subagent-ref",
      session_id: sessionId,
      name: "Explore workflow",
      status: error ? "failed" : "finished",
      error,
      envelope: { output: null, error, requests: 1, input_tokens: 10, output_tokens: 5 },
      started_at: "2026-01-01T00:00:00",
      finished_at: "2026-01-01T00:05:00",
    }) as MessagePart

  it("shows the mark, name and Finished for a clean envelope", () => {
    stubFetch()
    renderTurn(eventTurn([subagentRef(null)]))

    expect(screen.getByRole("button", { name: /Explore workflow/ })).toBeInTheDocument()
    expect(screen.getByText("Finished", { selector: "span" })).toBeInTheDocument()
  })

  it("shows Failed on an error envelope", () => {
    stubFetch()
    renderTurn(eventTurn([subagentRef("boom")]))

    expect(screen.getByText("Failed", { selector: "span" })).toBeInTheDocument()
  })

  it("opens the child session on click", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderTurn(eventTurn([subagentRef(null)]))

    await user.click(screen.getByRole("button", { name: /Explore workflow/ }))
    expect(useWorkspaceLayout.getState().subagentSessions.p1).toBe("child-1")
  })
})

describe("event text suppression for subagent parts", () => {
  it("shows no text line for an event carrying only subagent-ref parts", () => {
    stubFetch()
    renderTurn(
      eventTurn([
        { type: "text", text: "Dispatched a subagent" } as MessagePart,
        {
          type: "subagent-ref",
          session_id: "child-2",
          name: "Task",
          status: "finished",
          error: null,
          envelope: { output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 },
          started_at: "2026-01-01T00:00:00",
          finished_at: "2026-01-01T00:05:00",
        } as MessagePart,
      ]),
    )

    expect(screen.queryByText("Dispatched a subagent")).not.toBeInTheDocument()
  })

  it("drops the text line for a mixed run-ref and subagent-ref event too", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "COMPLETED" })
    renderTurn(
      eventTurn([
        { type: "text", text: "Run and subagent both fired" } as MessagePart,
        { type: "run-ref", run_id: RUN_ID, name: "cfg.yaml" },
        {
          type: "subagent-ref",
          session_id: "child-3",
          name: "Task",
          status: "finished",
          error: null,
          envelope: { output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 },
          started_at: "2026-01-01T00:00:00",
          finished_at: "2026-01-01T00:05:00",
        } as MessagePart,
      ]),
    )

    expect(screen.queryByText("Run and subagent both fired")).not.toBeInTheDocument()
    expect(await screen.findByRole("link", { name: /cfg\.yaml/ })).toBeInTheDocument()
  })
})

describe("event text line with no ref part", () => {
  it("still renders the first line when nothing else covers it", () => {
    stubFetch()
    renderTurn(eventTurn([{ type: "text", text: "Plain status update\nmore detail" } as MessagePart]))

    expect(screen.getByText("Plain status update")).toBeInTheDocument()
  })
})

describe("task-ref chip", () => {
  const TASK_ID = "55555555-5555-5555-5555-555555555555"

  it("renders Failed, the duration and the error detail for a failed task", () => {
    stubFetch()
    renderTurn(
      eventTurn([
        {
          type: "task-ref",
          task_id: TASK_ID,
          name: "Sync catalog",
          status: "failed",
          error: "boom",
          started_at: "2026-01-01T00:00:00",
          finished_at: "2026-01-01T00:05:00",
        } as MessagePart,
      ]),
    )

    expect(screen.getByText("Sync catalog")).toBeInTheDocument()
    expect(screen.getByText("Failed", { selector: "span" })).toBeInTheDocument()
    expect(screen.getByText("5m")).toBeInTheDocument()
    expect(screen.getByText("boom")).toBeInTheDocument()
  })
})

describe("subagent-ref chip outcome statuses", () => {
  it("renders Timed out as a disabled button when the session id is null", () => {
    stubFetch()
    renderTurn(
      eventTurn([
        {
          type: "subagent-ref",
          session_id: null,
          name: "Explore workflow",
          status: "timed_out",
          error: null,
          envelope: null,
          started_at: "2026-01-01T00:00:00",
          finished_at: null,
        } as MessagePart,
      ]),
    )

    const button = screen.getByRole("button", { name: /Explore workflow/ })
    expect(button).toBeDisabled()
    expect(screen.getByText("Timed out", { selector: "span" })).toBeInTheDocument()
  })

  it("renders no detail line for a finished subagent", () => {
    stubFetch()
    const { container } = renderTurn(
      eventTurn([
        {
          type: "subagent-ref",
          session_id: "child-4",
          name: "Explore workflow",
          status: "finished",
          error: null,
          envelope: { output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 },
          started_at: "2026-01-01T00:00:00",
          finished_at: "2026-01-01T00:05:00",
        } as MessagePart,
      ]),
    )

    expect(screen.getByText("Finished", { selector: "span" })).toBeInTheDocument()
    expect(container.querySelector(".line-clamp-2")).toBeNull()
  })
})

describe("subagent-input part", () => {
  it("renders the input's key/value lines", () => {
    stubFetch()
    renderTurn(
      eventTurn([{ type: "subagent-input", input: { task: "Explore configs", depth: 1 } } as MessagePart]),
    )

    expect(screen.getByText(/task: Explore configs/)).toBeInTheDocument()
    expect(screen.getByText(/depth: 1/)).toBeInTheDocument()
  })
})

describe("output part", () => {
  it("shows the summary immediately and folds the fields until toggled", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderTurn(
      assistantTurn([
        {
          type: "output",
          envelope: {
            output: { summary: "Explored 3 configs", detail: "no issues found" },
            error: null,
            requests: 2,
            input_tokens: 100,
            output_tokens: 50,
          },
        } as MessagePart,
      ]),
    )

    expect(screen.getByText("Explored 3 configs")).toBeInTheDocument()
    expect(screen.queryByText(/detail: no issues found/)).not.toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: "Details" }))
    expect(screen.getByText(/detail: no issues found/)).toBeInTheDocument()
  })

  it("renders nothing when the envelope carries an error", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        {
          type: "output",
          envelope: {
            output: { summary: "should not show" },
            error: "boom",
            requests: 0,
            input_tokens: 0,
            output_tokens: 0,
          },
        } as MessagePart,
      ]),
    )

    expect(screen.queryByText("should not show")).not.toBeInTheDocument()
  })
})

describe("dispatch tool entry", () => {
  it("renders the mark and name, folds away arguments, and opens the child on click", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderTurn({
      id: "m2",
      sessionId: "s1",
      role: "assistant",
      status: "complete",
      parts: [
        {
          type: "tool-call",
          id: "t1",
          name: "dispatch_subagent",
          args: { task: "Explore configs" },
          summary: JSON.stringify({ status: "dispatched", session_id: "child-9" }),
        } as MessagePart,
      ],
    })

    await user.click(screen.getByRole("button", { name: /Tools used/ }))
    const entry = screen.getByRole("button", { name: /dispatch_subagent/ })
    expect(screen.queryByText(/Explore configs/)).not.toBeInTheDocument()

    await user.click(entry)
    expect(useWorkspaceLayout.getState().subagentSessions.p1).toBe("child-9")
  })

  it("renders an ordinary tool entry unchanged", async () => {
    stubFetch()
    const user = userEvent.setup()
    renderTurn({
      id: "m3",
      sessionId: "s1",
      role: "assistant",
      status: "complete",
      parts: [
        {
          type: "tool-call",
          id: "t2",
          name: "list_networks",
          args: { project: "demo" },
          summary: "3 networks found",
        } as MessagePart,
      ],
    })

    await user.click(screen.getByRole("button", { name: /Tools used/ }))
    await user.click(screen.getByRole("button", { name: /list_networks/ }))

    expect(screen.getByText(/"demo"/)).toBeInTheDocument()
    expect(screen.getByText(/3 networks found/)).toBeInTheDocument()
  })
})

describe("inline reference chips in text", () => {
  const NETWORK_ID = "55555555-5555-5555-5555-555555555555"
  const REPORT_ID = "66666666-6666-6666-6666-666666666666"

  const NETWORK: NetworkResponse = {
    id: NETWORK_ID,
    filename: "base.nc",
    name: "Base network",
    project_id: "p1",
    effective_role: "editor",
    created_at: "2026-01-01T00:00:00Z",
    record_missing: false,
    record_size: 2_400_000,
  }

  const REPORT: ReportResponse = {
    id: REPORT_ID,
    name: "Overview",
    project_id: "p1",
    effective_role: "editor",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    markdown: "# Title",
  }

  it("renders a :run directive inline as a link named by its configfile", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    renderTurn(assistantTurn([{ type: "text", text: `Starting :run{id="${RUN_ID}"} now.` }]))

    expect(screen.getByText(/Starting/)).toBeInTheDocument()
    const link = await screen.findByRole("link", { name: /config\/test\/config\.validator\.yaml/ })
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    expect(screen.getByText(/now\./)).toBeInTheDocument()
  })

  it("renders :network and :report directives inline with their names", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/networks/${NETWORK_ID}`, NETWORK)
    fetch.route(`/api/v1/reports/${REPORT_ID}`, REPORT)
    renderTurn(
      assistantTurn([
        { type: "text", text: `See :network{id="${NETWORK_ID}"} and :report{id="${REPORT_ID}"}.` },
      ]),
    )

    expect(await screen.findByText("Base network")).toBeInTheDocument()
    expect(await screen.findByText("Overview")).toBeInTheDocument()
  })

  it("leaves an unknown-kind directive and an id-less run directive as literal text", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "text", text: 'Task :task{id="x"} and empty :run{} stay literal.' }]))

    expect(screen.getByText(/:task\{id="x"\}/)).toBeInTheDocument()
    expect(screen.getByText(/:run\{\}/)).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("renders an unresolved run id as not-found text inline", async () => {
    const badId = "deadbeef-0000-0000-0000-000000000000"
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${badId}`, { detail: "not found" }, 404)
    renderTurn(assistantTurn([{ type: "text", text: `See :run{id="${badId}"} for details.` }]))

    expect(await screen.findByText("Run deadbeef not found")).toBeInTheDocument()
  })

  it("hides a trailing half-written :run directive while streaming", () => {
    stubFetch()
    renderTurn({
      id: "m1",
      sessionId: "s1",
      role: "assistant",
      status: "streaming",
      parts: [{ type: "text", text: 'Starting the run :run{id="ab' } as MessagePart],
    })

    expect(screen.getByText(/Starting the run/)).toBeInTheDocument()
    expect(screen.queryByText(/:run/)).not.toBeInTheDocument()
  })

  it("shows the same trailing fragment literally once the turn is complete", () => {
    stubFetch()
    renderTurn({
      id: "m1",
      sessionId: "s1",
      role: "assistant",
      status: "complete",
      parts: [{ type: "text", text: 'Starting the run :run{id="ab' } as MessagePart],
    })

    expect(screen.getByText(/:run\{id="ab/)).toBeInTheDocument()
  })

  it("leaves a directive inside inline code literal", () => {
    stubFetch()
    renderTurn(
      assistantTurn([{ type: "text", text: `Use \`:run{id="${RUN_ID}"}\` in code.` }]),
    )

    expect(screen.getByText(`:run{id="${RUN_ID}"}`, { selector: "code" })).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })
})

describe("turn thumbs", () => {
  it("shows no thumbs on a streaming assistant turn", () => {
    stubFetch()
    renderTurn({
      id: "m1",
      sessionId: "s1",
      role: "assistant",
      status: "streaming",
      parts: [{ type: "text", text: "Working on it" }],
    })

    expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Bad answer" })).not.toBeInTheDocument()
  })

  it("shows no thumbs on a user turn", () => {
    stubFetch()
    render(
      <PlotDataProvider>
        <ChatMessage
          view={{ id: "m1", sessionId: "s1", role: "user", status: "complete", parts: [{ type: "text", text: "Hi" }] }}
        />
      </PlotDataProvider>,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Bad answer" })).not.toBeInTheDocument()
  })

  it("shows thumbs on a complete assistant turn", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "text", text: "The answer" }]))

    expect(screen.getByRole("button", { name: "Good answer" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Bad answer" })).toBeInTheDocument()
  })

  it("renders no footer at all in local mode for an otherwise-empty complete turn", () => {
    stubFetch()
    render(
      <AuthContext.Provider value={{ ...AUTH, deploymentMode: "local" }}>
        <PlotDataProvider>
          <ChatMessage view={assistantTurn([])} />
        </PlotDataProvider>
      </AuthContext.Provider>,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="ai-turn-actions"]')).toBeNull()
  })
})
