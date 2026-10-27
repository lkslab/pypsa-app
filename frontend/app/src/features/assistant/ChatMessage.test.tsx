/**
 * How a single turn renders each part kind. The chip's own status logic lives
 * in RunChip.test; here we only assert the parts reach the right renderer.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MessagePart, ReportResponse } from "@/lib/api/client"
import { resetSeen } from "@/lib/api/queries"
import { AuthContext, type AuthState } from "@/stores/auth"
import { useBoardFocus } from "@/stores/board-focus"
import { useTabStore } from "@/stores/tabs"
import { LIST_META, RUN, stubFetch, testQueryClient, wrapper } from "@/test/query-harness"
import { ChatMessage } from "./ChatMessage"
import type { TurnView } from "./turn"

const AUTH: AuthState = {
  mode: "authenticated",
  deploymentMode: "server",
  user: null,
  version: null,
  runsEnabled: true,
  agent: "unconfigured",
  agentModels: [],
  execEnabled: false,
  setupRequired: false,
  registrationEnabled: false,
  passwordLoginEnabled: true,
  oidcEnabled: false,
  oidcProviderName: null,
  isAdmin: false,
  canAdminister: false,
  canConfigureModels: false,
  sharing: { instanceVisible: false, memberLookup: false },
}

// A plot or custom-figure part renders through ChatChart, which mounts an
// EChart. Stand in for the real module the same way EChart.test.tsx does,
// since jsdom cannot render one.
vi.mock("echarts", () => ({
  init: vi.fn(() => ({ setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn(), dispatchAction: vi.fn(), on: vi.fn(), off: vi.fn() })),
}))
vi.mock("echarts/theme/dark", () => ({}))

const RUN_ID = "33333333-3333-3333-3333-333333333333"

function assistantTurn(parts: MessagePart[]): TurnView {
  return { id: "m1", sessionId: "s1", role: "assistant", parts, status: "complete" }
}

function renderTurn(view: TurnView) {
  return render(
      <ChatMessage view={view} />,
    { wrapper: wrapper(testQueryClient()) },
  )
}

function eventTurn(parts: MessagePart[]): TurnView {
  return { id: "e2", sessionId: "s1", role: "event", status: "complete", parts }
}

let restoreClipboard: (() => void) | undefined

beforeEach(() => {
  useTabStore.setState({ projects: {}, activeProjectId: "p1" })
})

afterEach(() => {
  vi.unstubAllGlobals()
  restoreClipboard?.()
  restoreClipboard = undefined
})

describe("ChatMessage parts", () => {
  it("renders a user row's skill part as a chip before its text", () => {
    stubFetch()
    renderTurn({
      id: "u1",
      sessionId: "s1",
      role: "user",
      status: "complete",
      parts: [
        { type: "skill", name: "study" },
        { type: "text", text: "Model Germany" },
      ],
    })

    const chip = screen.getByText("/study")
    expect(chip).toHaveTextContent("Study")
    expect(chip.compareDocumentPosition(screen.getByText("Model Germany"))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
  })

  it("renders a skill-only user row as just the chip", () => {
    stubFetch()
    renderTurn({
      id: "u2",
      sessionId: "s1",
      role: "user",
      status: "complete",
      parts: [{ type: "skill", name: "study" }],
    })

    expect(screen.getByText("/study")).toBeInTheDocument()
  })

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

  it("renders the compaction marker after the text and the change card", () => {
    stubFetch()
    renderTurn(
      assistantTurn([
        { type: "compaction" },
        { type: "text", text: "All done here" },
        {
          type: "change-card",
          files: [{ path: "config/config.yaml", status: "modified", additions: 3, deletions: 1 }],
          from_tree: "aaa",
          to_tree: "bbb",
        },
      ]),
    )

    const marker = screen.getByText("Context compacted")
    expect(screen.getByText(/now works from a summary of the conversation/)).toBeInTheDocument()
    for (const before of [screen.getByText("All done here"), screen.getByText("config/config.yaml")]) {
      expect(before.compareDocumentPosition(marker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it("renders no compaction marker without the part", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "text", text: "Plain reply" }]))
    expect(screen.queryByText("Context compacted")).not.toBeInTheDocument()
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

const QUESTION: MessagePart = {
  type: "question",
  id: "c1",
  key: "sectors",
  position: 4,
  total: 14,
  question: "Which sectors does the study couple?",
  kind: "single",
  options: [
    { value: "all", label: "All sectors coupled", detail: "", default: true },
    { value: "electricity", label: "Electricity only", detail: "", default: false },
  ],
  presets: [],
  fields: [],
  unit: null,
  hint: null,
}

describe("ChatMessage question cards", () => {
  it("renders a reply's question part as a live card that posts the chosen value", async () => {
    stubFetch()
    const onAnswer = vi.fn()
    render(
      <ChatMessage
        view={assistantTurn([{ type: "text", text: "First, the sectors." }, QUESTION])}
        isLast
        questionActions={new Map([["c1", { onAnswer, onTypeInstead: vi.fn() }]])}
      />,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.getByText("First, the sectors.")).toBeInTheDocument()
    expect(screen.getByText("4 / 14 · sectors")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /Electricity only/ }))
    expect(onAnswer).toHaveBeenCalledWith(["electricity"])
  })

  it("compacts the card to the answer the next message carried", () => {
    stubFetch()
    render(
      <ChatMessage
        view={assistantTurn([QUESTION])}
        answers={new Map([["c1", { type: "answer", question_id: "c1", key: "sectors", values: ["electricity"] }]])}
      />,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.getByText("Electricity only")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /All sectors/ })).not.toBeInTheDocument()
  })

  it("compacts each card of a batch to its own answer, the rest inert", () => {
    stubFetch()
    const carriers: MessagePart = { ...QUESTION, id: "c2", key: "carriers", position: 5 }
    render(
      <ChatMessage
        view={assistantTurn([QUESTION, carriers])}
        answers={new Map([["c1", { type: "answer", question_id: "c1", key: "sectors", values: ["electricity"] }]])}
      />,
      { wrapper: wrapper(testQueryClient()) },
    )

    const cards = document.querySelectorAll('[data-slot="question-card"]')
    expect([...cards].map((c) => c.getAttribute("data-state"))).toEqual(["answered", "stale"])
    expect(screen.getByText("Not answered here; the conversation moved on below.")).toBeInTheDocument()
  })

  it("draws a batch's footer under live cards and sends through it", async () => {
    stubFetch()
    const onSend = vi.fn()
    const carriers: MessagePart = { ...QUESTION, id: "c2", key: "carriers", position: 5 }
    render(
      <ChatMessage
        view={assistantTurn([QUESTION, carriers])}
        isLast
        questionActions={new Map()}
        picks={{ c1: ["electricity"], c2: ["all"] }}
        batch={{ total: 2, picked: 2, onSend }}
      />,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.getAllByRole("button", { name: /Electricity only/ })[0]).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(screen.getByRole("button", { name: /Send answers/ }))
    expect(onSend).toHaveBeenCalled()
  })

  it("draws an older unanswered card inert", () => {
    stubFetch()
    renderTurn(assistantTurn([QUESTION]))
    expect(screen.getByText("Not answered here; the conversation moved on below.")).toBeInTheDocument()
  })

  it("renders nothing for a user row that only carries a card answer", () => {
    stubFetch()
    const { container } = renderTurn({
      id: "u3",
      sessionId: "s1",
      role: "user",
      status: "complete",
      parts: [{ type: "answer", question_id: "c1", key: "sectors", values: ["electricity"] }],
    })
    expect(container.querySelector('[data-from="user"]')).toBeNull()
  })

  it("keeps a typed answer's bubble", () => {
    stubFetch()
    renderTurn({
      id: "u4",
      sessionId: "s1",
      role: "user",
      status: "complete",
      parts: [
        { type: "answer", question_id: "c1", key: "sectors", values: [] },
        { type: "text", text: "Heat plus industry" },
      ],
    })
    expect(screen.getByText("Heat plus industry")).toBeInTheDocument()
  })
})

describe("reply logo", () => {
  const streamingTurn: TurnView = { ...assistantTurn([]), status: "streaming" }

  it("mounts a completed turn at rest with no pulse", () => {
    stubFetch()
    renderTurn(assistantTurn([{ type: "text", text: "Done." }]))

    expect(screen.queryByRole("status")).toBeNull()
    expect(document.querySelector('[data-slot="thinking-pulse"]')).toBeNull()
  })

  it("pulses the dots while thinking", () => {
    stubFetch()
    renderTurn(streamingTurn)

    expect(screen.getByRole("status", { name: "Thinking" })).toBeInTheDocument()
    expect(document.querySelector('[data-slot="thinking-pulse"]')).not.toBeNull()
  })

  it("shows a static Thinking label instead of the pulse under reduced motion", () => {
    stubFetch()
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    renderTurn(streamingTurn)

    expect(screen.getByRole("status", { name: "Thinking" })).toHaveTextContent("Thinking…")
    expect(document.querySelector('[data-slot="thinking-pulse"]')).toBeNull()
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

describe("tool entries", () => {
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

  const call = (over: Record<string, unknown>): MessagePart =>
    ({ type: "tool-call", summary: "ok", args: {}, ...over }) as MessagePart

  const nested = [
    call({ id: "p1", name: "delegate", summary: "done" }),
    call({ id: "c1", name: "read_file", agent: "diagnostician", parent_id: "p1" }),
    call({ id: "c2", name: "run_shell", agent: "diagnostician", parent_id: "p1" }),
  ]

  async function expectNested(view: TurnView) {
    const user = userEvent.setup()
    const { container } = renderTurn(view)
    // Parent plus two children.
    await user.click(screen.getByRole("button", { name: /Tools used \(3\)/ }))
    const group = container.querySelector('[data-slot="ai-tool-children"]')!
    expect(group).not.toBeNull()
    expect(group).toHaveTextContent("read_file")
    expect(group).toHaveTextContent("run_shell")
    expect(group.textContent?.match(/diagnostician/g)).toHaveLength(2)
    // The parent sits outside the nested group, the children inside it.
    expect(group).not.toHaveTextContent("delegate")
    const entries = container.querySelectorAll('[data-slot="ai-tool-entry"]')
    expect(entries).toHaveLength(3)
    expect(entries[0]).toHaveTextContent("delegate")
    expect(entries[0]).not.toHaveTextContent("diagnostician")
  }

  it("nests tagged children under their parent from persisted parts", async () => {
    stubFetch()
    await expectNested(assistantTurn(nested))
  })

  it("nests tagged children under their parent from a live streaming view", async () => {
    stubFetch()
    await expectNested({
      id: "live",
      sessionId: "s1",
      role: "assistant",
      status: "streaming",
      parts: nested.map((p) => ({ ...p, summary: "" }) as MessagePart),
    })
  })

  it("keeps a call whose parent is missing at the top level", async () => {
    stubFetch()
    const user = userEvent.setup()
    const { container } = renderTurn(
      assistantTurn([call({ id: "c9", name: "read_file", agent: "diagnostician", parent_id: "gone" })]),
    )
    await user.click(screen.getByRole("button", { name: /Tools used \(1\)/ }))
    expect(container.querySelector('[data-slot="ai-tool-children"]')).toBeNull()
    expect(screen.getByText("Run diagnostician")).toBeInTheDocument()
  })
})

describe("inline reference chips in text", () => {
  const NETWORK_PATH = "results/networks/base.record"
  const REPORT_ID = "66666666-6666-6666-6666-666666666666"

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
    fetch.route("/api/v1/projects/p1/networks", {
      data: [{ path: NETWORK_PATH, name: "Base network", state: "ready", origin: "workflow" }],
    })
    fetch.route(`/api/v1/reports/${REPORT_ID}`, REPORT)
    renderTurn(
      assistantTurn([
        { type: "text", text: `See :network{id="${NETWORK_PATH}"} and :report{id="${REPORT_ID}"}.` },
      ]),
    )

    expect(await screen.findByText("Base network")).toBeInTheDocument()
    expect(await screen.findByText("Overview")).toBeInTheDocument()
  })

  it("renders a report-ref part as a single report chip", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/reports/${REPORT_ID}`, REPORT)
    renderTurn(assistantTurn([{ type: "report-ref", report_id: REPORT_ID, name: "Overview" }]))

    expect(await screen.findByText("Overview")).toBeInTheDocument()
    expect(screen.getAllByText("Overview")).toHaveLength(1)
  })

  describe("chart-ref", () => {
    const NET = "results/networks/base.record"
    const REF: MessagePart = {
      type: "chart-ref",
      project_id: "p1",
      scope_kind: "network",
      scope_id: NET,
      entry_id: "e1",
      title: "Energy balance",
      gist: "Wind carries the winter, gas the dark weeks.",
    }
    const HREF = `/projects/p1/networks/${NET}?section=results`

    beforeEach(() => {
      useBoardFocus.setState({ target: null })
      resetSeen()
    })

    it("renders a compact card linking to the network's Results, title and gist, no chart", () => {
      stubFetch()
      renderTurn(assistantTurn([REF]))

      const link = screen.getByRole("link", { name: /Energy balance/ })
      expect(link).toHaveAttribute("href", HREF)
      expect(link).toHaveTextContent("Wind carries the winter, gas the dark weeks.")
      expect(link).toHaveTextContent("Open in Results")
      expect(document.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
      expect(document.querySelector("canvas")).not.toBeInTheDocument()
    })

    it("opens the network tab on Results, asks it to scroll to the entry, and notes the open", async () => {
      const http = stubFetch()
      useTabStore.setState({
        activeProjectId: "p1",
        projects: { p1: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
      })
      renderTurn(assistantTurn([REF]))

      await userEvent.click(screen.getByRole("link", { name: /Energy balance/ }))

      const [entry] = useTabStore.getState().projects.p1.groups[0].entries
      expect(entry.desc).toEqual({ kind: "network", path: NET })
      expect(entry.state.section).toBe("results")
      expect(useBoardFocus.getState().target).toEqual({ scope: `network:${NET}`, entryId: "e1" })
      await waitFor(() =>
        expect(http.requests.find((r) => r.path === "/api/v1/projects/p1/boards/e1/seen")?.body).toEqual({
          kind: "opened_from_chat",
        }),
      )
    })

    it("navigates to the address when the chart's project is not the active one", async () => {
      stubFetch()
      useTabStore.setState({ projects: {}, activeProjectId: "p2" })
      function Probe() {
        const { pathname, search } = useLocation()
        return <output data-testid="location">{pathname + search}</output>
      }
      render(
        <>
          <ChatMessage view={assistantTurn([REF])} />
          <Probe />
        </>,
        { wrapper: wrapper(testQueryClient()) },
      )

      await userEvent.click(screen.getByRole("link", { name: /Energy balance/ }))

      expect(screen.getByTestId("location")).toHaveTextContent(HREF)
      expect(useTabStore.getState().projects.p2).toBeUndefined()
      expect(useBoardFocus.getState().target).toEqual({ scope: `network:${NET}`, entryId: "e1" })
    })

    it("opens a run's input chart on the run tab's Inputs section", async () => {
      stubFetch()
      useTabStore.setState({
        activeProjectId: "p1",
        projects: { p1: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
      })
      const ref: MessagePart = { ...REF, scope_kind: "run", scope_id: "r1", title: "The transmission grid today" }
      renderTurn(assistantTurn([ref]))

      const link = screen.getByRole("link", { name: /transmission grid/ })
      expect(link).toHaveAttribute("href", "/projects/p1/runs/r1?section=inputs")
      expect(link).toHaveTextContent("Open in Inputs")
      await userEvent.click(link)

      const [entry] = useTabStore.getState().projects.p1.groups[0].entries
      expect(entry.desc).toEqual({ kind: "run", runId: "r1" })
      expect(entry.state.section).toBe("inputs")
      expect(useBoardFocus.getState().target).toEqual({ scope: "run:r1", entryId: "e1" })
    })

    it("opens a planned run's input chart on its tab, which has one section", async () => {
      stubFetch()
      useTabStore.setState({
        activeProjectId: "p1",
        projects: { p1: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" } },
      })
      const ref: MessagePart = { ...REF, scope_kind: "planned", scope_id: "s1", title: "Existing power plants" }
      renderTurn(assistantTurn([ref]))

      const link = screen.getByRole("link", { name: /Existing power plants/ })
      expect(link).toHaveAttribute("href", "/projects/p1/planned/s1")
      await userEvent.click(link)

      const [entry] = useTabStore.getState().projects.p1.groups[0].entries
      expect(entry.desc).toEqual({ kind: "planned", sessionId: "s1" })
      expect(useBoardFocus.getState().target).toEqual({ scope: "planned:s1", entryId: "e1" })
    })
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

  it("renders a code span holding exactly one directive as a chip", async () => {
    const fetch = stubFetch()
    fetch.route(`/api/v1/runs/${RUN_ID}`, {
      ...RUN,
      id: RUN_ID,
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    renderTurn(assistantTurn([{ type: "text", text: `Run \`:run{id="${RUN_ID}"}\` finished.` }]))

    const link = await screen.findByRole("link", { name: /config\/test\/config\.validator\.yaml/ })
    expect(link).toHaveAttribute("href", `/projects/p1/runs/${RUN_ID}`)
    expect(screen.queryByText(/:run\{/)).not.toBeInTheDocument()
  })

  it("leaves a directive inside a mixed-content code span literal", () => {
    stubFetch()
    const span = `:run{id="${RUN_ID}"} in a sentence`
    renderTurn(assistantTurn([{ type: "text", text: `Use \`${span}\` in code.` }]))

    expect(screen.getByText(span, { selector: "code" })).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("leaves a directive inside a fenced block literal", () => {
    stubFetch()
    renderTurn(
      assistantTurn([{ type: "text", text: `Example:\n\n\`\`\`\n:run{id="${RUN_ID}"}\n\`\`\`\n` }]),
    )

    expect(screen.getByText(/:run\{id=/, { selector: "code, code *" })).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("leaves a code span with an id-less or a second directive literal", () => {
    stubFetch()
    const pair = `:run{id="${RUN_ID}"}:run{id="${RUN_ID}"}`
    renderTurn(assistantTurn([{ type: "text", text: `Try \`:run{}\` or \`${pair}\`.` }]))

    expect(screen.getByText(":run{}", { selector: "code" })).toBeInTheDocument()
    expect(screen.getByText(pair, { selector: "code" })).toBeInTheDocument()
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
        <ChatMessage
          view={{ id: "m1", sessionId: "s1", role: "user", status: "complete", parts: [{ type: "text", text: "Hi" }] }}
        />,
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
          <ChatMessage view={assistantTurn([])} />
      </AuthContext.Provider>,
      { wrapper: wrapper(testQueryClient()) },
    )

    expect(screen.queryByRole("button", { name: "Good answer" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="ai-turn-actions"]')).toBeNull()
  })
})
