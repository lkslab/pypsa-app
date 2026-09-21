/**
 * How a single turn renders each part kind. The chip's own status logic lives
 * in RunChip.test; here we only assert the parts reach the right renderer.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { LIST_META, RUN, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { ChatMessage } from "./ChatMessage"
import type { TurnView } from "./turn"

// A json figure part renders FigureCard, which mounts an EChart. Stand in for
// the real module the same way EChart.test.tsx does, since jsdom cannot render one.
vi.mock("echarts", () => ({
  init: vi.fn(() => ({ setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn(), dispatchAction: vi.fn() })),
}))
vi.mock("echarts/theme/dark", () => ({}))

const RUN_ID = "33333333-3333-3333-3333-333333333333"

function assistantTurn(parts: MessagePart[]): TurnView {
  return { id: "m1", sessionId: "s1", role: "assistant", parts, status: "complete" }
}

function renderTurn(view: TurnView) {
  return render(<ChatMessage view={view} />, { wrapper: wrapper(testQueryClient()) })
}

function eventTurn(parts: MessagePart[]): TurnView {
  return { id: "e2", sessionId: "s1", role: "event", status: "complete", parts }
}

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
  useWorkspaceLayout.setState({ subagentSessions: {} })
})

afterEach(() => vi.unstubAllGlobals())

describe("ChatMessage parts", () => {
  it("renders a run-ref part as a chip linking to the run", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "COMPLETED" })
    renderTurn(assistantTurn([{ type: "run-ref", run_id: RUN_ID, name: "cfg.yaml" }]))

    const link = await screen.findByRole("link", { name: /cfg\.yaml/ })
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
  })

  it("renders a report-ref part as a report link", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "report-ref", report_id: "r1", name: "Dispatch summary" }]))

    expect(screen.getByText("Dispatch summary")).toBeInTheDocument()
  })

  it("renders nothing for an unknown part type", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "mystery" } as unknown as MessagePart]))

    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("renders a change-card part with file rows, linking to the Changes tab", () => {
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
    expect(screen.getByRole("link")).toHaveAttribute("href", "/projects/p1/changes")
  })

  const FIGURE_SRC = "/api/v1/agent/sessions/s1/figures/abc123.png"

  it("renders an image figure part with a session-scoped src and its name as alt text", () => {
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
    expect(screen.getByText("Installed capacity by carrier")).toBeInTheDocument()
  })

  it("wraps the image in a link to the full-size figure that opens in a new tab", () => {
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
    const anchor = img.closest("a")
    expect(anchor).not.toBeNull()
    expect(anchor).toHaveAttribute("href", FIGURE_SRC)
    expect(anchor).toHaveAttribute("target", "_blank")
    expect(anchor).toHaveAttribute("rel", "noreferrer")
  })

  it("offers an Open link for an image figure even without a caption", () => {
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
    expect(open).toHaveAttribute("rel", "noreferrer")
  })

  it("renders an html figure part as a sandboxed iframe", () => {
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

    const iframe = document.querySelector("iframe")
    expect(iframe).not.toBeNull()
    expect(iframe).toHaveAttribute("src", "/api/v1/agent/sessions/s1/figures/def456.html")
    expect(iframe).toHaveAttribute("sandbox", "allow-scripts")
  })

  it("offers an Open link for an html figure too", () => {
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

    const open = screen.getByRole("link", { name: "Open" })
    expect(open).toHaveAttribute("href", "/api/v1/agent/sessions/s1/figures/def456.html")
    expect(open).toHaveAttribute("target", "_blank")
  })

  it("routes a json figure part to FigureCard instead of the image/iframe path", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/agent/sessions/s1/figures/fig1", {
      version: 1,
      option: { series: [] },
      datasets: {},
    })
    renderTurn(
      assistantTurn([
        {
          type: "figure",
          figure_id: "fig1",
          name: "Load duration curve",
          caption: "2023 vs 2024",
          media_type: "application/json",
        },
      ]),
    )

    expect(screen.getByText("Load duration curve")).toBeInTheDocument()
    expect(screen.getByText("2023 vs 2024")).toBeInTheDocument()
    expect(document.querySelector("iframe")).toBeNull()
    expect(screen.queryByRole("img")).not.toBeInTheDocument()
    await waitFor(() =>
      expect(fetch.requests.some((r) => r.path === "/api/v1/agent/sessions/s1/figures/fig1")).toBe(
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

  it("shows only the first text line and never the log tail", async () => {
    const fetch = stubFetch()
    fetch.route("/api/v1/runs/", { data: [], meta: LIST_META })
    fetch.route(`/api/v1/runs/${RUN_ID}`, { ...RUN, id: RUN_ID, status: "FAILED" })
    renderTurn(eventTurn)

    expect(screen.getByText(/finished with status FAILED/)).toBeInTheDocument()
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

describe("subagent-ref chip", () => {
  const subagentRef = (error: string | null, sessionId = "child-1"): MessagePart =>
    ({
      type: "subagent-ref",
      session_id: sessionId,
      name: "Explore workflow",
      envelope: { output: null, error, requests: 1, input_tokens: 10, output_tokens: 5 },
    }) as MessagePart

  it("shows the mark, name and Finished for a clean envelope", () => {
    stubFetch()
    renderTurn(eventTurn([subagentRef(null)]))

    expect(screen.getByRole("button", { name: /Explore workflow/ })).toBeInTheDocument()
    expect(screen.getByText("Finished")).toBeInTheDocument()
  })

  it("shows Failed on an error envelope", () => {
    stubFetch()
    renderTurn(eventTurn([subagentRef("boom")]))

    expect(screen.getByText("Failed")).toBeInTheDocument()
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
          envelope: { output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 },
        } as MessagePart,
      ]),
    )

    expect(screen.queryByText("Dispatched a subagent")).not.toBeInTheDocument()
  })

  it("keeps the text line for a mixed run-ref and subagent-ref event", async () => {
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
          envelope: { output: null, error: null, requests: 0, input_tokens: 0, output_tokens: 0 },
        } as MessagePart,
      ]),
    )

    expect(screen.getByText("Run and subagent both fired")).toBeInTheDocument()
    expect(await screen.findByRole("link", { name: /cfg\.yaml/ })).toBeInTheDocument()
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

    await user.click(screen.getByRole("button"))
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
