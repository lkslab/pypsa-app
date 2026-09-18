/**
 * How a single turn renders each part kind. The chip's own status logic lives
 * in RunChip.test; here we only assert the parts reach the right renderer.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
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

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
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
