/**
 * The context view lists what the session's agent read and wrote, from the tool
 * calls in its messages, and opens each as a file tab of the active project.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { useTabStore } from "@/stores/tabs"
import { EMPTY_CONTENTS, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { ContextPanel } from "./ContextPanel"

type AgentMessage = components["schemas"]["AgentMessageResponse"]
type Part = NonNullable<AgentMessage["parts"]["parts"]>[number]

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const MESSAGES_PATH = "/api/v1/agent/sessions/s1/messages"
const TOOLS_PATH = "/api/v1/agent/sessions/s1/tools"
const SUBAGENTS_PATH = "/api/v1/agent/sessions/s1/subagents"
const SESSION_PATH = "/api/v1/agent/sessions/s1"
const SESSION: components["schemas"]["AgentSessionResponse"] = {
  id: "s1",
  name: "chat",
  model: null,
  project_id: PROJECT_ID,
  created_at: "2026-09-08T10:00:00Z",
  updated_at: "2026-09-08T10:00:00Z",
}
const TOOLS = [
  { name: "read_file", description: "Read a file. Paths are relative.", parameters: {} },
  { name: "plot_network", description: "Chart a network.", parameters: {} },
]
const SUBAGENTS = [
  {
    name: "network_analyst",
    source: "src/agent/network_analyst.py",
    tools: [
      { name: "list_cards", description: "List the plot cards. Read it first.", parameters: {} },
      { name: "render_card", description: "Render one card.", parameters: {} },
    ],
  },
]

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({
    activeProjectId: PROJECT_ID,
    projects: {
      [PROJECT_ID]: {
        groups: [{ id: "g1", entries: [], activeKey: null }],
        focusedGroupId: "g1",
      },
    },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  useTabStore.setState({ projects: {}, activeProjectId: null })
})

const call = (name: string, args: Record<string, unknown>): Part => ({
  type: "tool-call",
  id: `${name}:${JSON.stringify(args)}`,
  name,
  args,
  summary: "ok",
})

const assistant = (id: string, parts: Part[]): AgentMessage => ({
  id,
  role: "assistant",
  parts: { version: 1, parts },
  status: "complete",
  created_at: "2026-09-08T10:00:00Z",
})

const PROJECT: components["schemas"]["ProjectResponse"] = {
  id: PROJECT_ID,
  name: "Project",
  effective_role: "owner",
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const setup = (messages: AgentMessage[], reportId: string | null = null) => {
  http.route(MESSAGES_PATH, messages)
  http.route(SESSION_PATH, SESSION)
  // The report is the project's, not the session's (lkslab/pypsa-app#495).
  http.route(`/api/v1/projects/${PROJECT_ID}`, { ...PROJECT, report_id: reportId })
  http.route(TOOLS_PATH, TOOLS)
  http.route(SUBAGENTS_PATH, SUBAGENTS)
  // The Project report is one of the project's own, so it opens as a tab.
  http.route(`/api/v1/projects/${PROJECT_ID}/contents`, {
    ...EMPTY_CONTENTS,
    reports: reportId
      ? [
          {
            id: reportId,
            name: "Project report",
            created_at: "2026-09-01T00:00:00Z",
            updated_at: "2026-09-01T00:00:00Z",
            network_paths: [],
          },
        ]
      : [],
  })
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <ContextPanel sessionId="s1" projectId={PROJECT_ID} />
    </Wrapper>,
  )
}

const openTabs = () => useTabStore.getState().projects[PROJECT_ID].groups[0].entries.map((e) => e.desc)

describe("ContextPanel", () => {
  it("lists workdir files and artifacts apart, with their access counts", async () => {
    setup([
      assistant("m1", [
        call("read_file", { path: "config/config.yaml" }),
        call("read_artifact", { name: "specs.yaml" }),
      ]),
      assistant("m2", [
        call("edit_file", {
          path: "config/config.yaml",
          old_string: "a",
          new_string: "b",
        }),
      ]),
    ])
    expect((await screen.findAllByTitle("Open config/config.yaml")).length).toBeGreaterThan(0)
    expect(screen.getByText("read ×1, written ×1")).toBeTruthy()
    expect(screen.getByText(/project files \(1\)/i)).toBeTruthy()
    expect(screen.getByText(/session artifacts \(1\)/i)).toBeTruthy()
    expect(screen.getAllByText("specs.yaml").length).toBeGreaterThan(0)
  })

  it("lists the project report once a turn wrote to it and opens its tab", async () => {
    setup(
      [
        assistant("m1", [
          call("edit_report", { old_string: "a", new_string: "b" }),
          call("edit_report", { old_string: "b", new_string: "c" }),
          call("read_report", {}),
        ]),
      ],
      "r9",
    )
    expect(await screen.findByTitle("Open the project report")).toBeTruthy()
    expect(screen.getByText("2 updates")).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("Open the project report"))
    expect(openTabs()).toEqual([{ kind: "report", reportId: "r9" }])
  })

  it("shows no project report row before the project holds one or a turn writes to it", async () => {
    setup([assistant("m1", [call("read_file", { path: "Snakefile" })])])
    expect((await screen.findAllByTitle("Open Snakefile")).length).toBeGreaterThan(0)
    expect(screen.queryByTitle("Open the project report")).toBeNull()
  })

  it("offers the project report row after a write even before the project holds one, making it on click", async () => {
    setup([assistant("m1", [call("save_report", { content: "### Merit order" })])])
    http.route(`/api/v1/projects/${PROJECT_ID}/report`, {
      id: "pr1",
      name: "Project report",
      markdown: "",
      project_id: PROJECT_ID,
      effective_role: "editor",
      created_at: "2026-09-01T00:00:00Z",
      updated_at: "2026-09-01T00:00:00Z",
    })

    expect(await screen.findByTitle("Open the project report")).toBeTruthy()
    expect(screen.getByText("1 update")).toBeTruthy()
    await userEvent.setup().click(screen.getByTitle("Open the project report"))

    await waitFor(() => expect(openTabs()).toEqual([{ kind: "report", reportId: "pr1" }]))
    expect(http.requests.some((r) => r.path === `/api/v1/projects/${PROJECT_ID}/report`)).toBe(true)
  })

  it("opens a workdir file as a file tab, and an artifact with its session", async () => {
    setup([
      assistant("m1", [call("read_file", { path: "Snakefile" }), call("write_artifact", { name: "specs.yaml" })]),
    ])
    const user = userEvent.setup()
    await user.click((await screen.findAllByTitle("Open Snakefile"))[0])
    expect(openTabs()).toEqual([{ kind: "file", path: "Snakefile" }])
    await user.click(screen.getAllByTitle("Open specs.yaml")[0])
    expect(openTabs()).toEqual([
      { kind: "file", path: "Snakefile" },
      { kind: "file", path: "specs.yaml", sessionId: "s1" },
    ])
  })

  it("lists every call in order, a command by its first line, pointing at what it touched", async () => {
    setup([
      assistant("m1", [
        call("run_shell", { command: "git status --short\ngit log" }),
        call("read_file", { path: "Snakefile" }),
      ]),
    ])
    expect(await screen.findByText(/calls \(2\)/i)).toBeTruthy()
    expect(screen.getByText("git status --short")).toBeTruthy()
    expect(screen.getByTitle("call #1: run_shell")).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("run_shell: git status --short"))
    expect(openTabs()).toEqual([])
    await user.click(screen.getAllByTitle("Open Snakefile")[0])
    expect(openTabs()).toEqual([{ kind: "file", path: "Snakefile" }])
    // The file row carries the chip of the call that read it.
    expect(screen.getAllByTitle("call #2: read_file")).toHaveLength(2)
  })

  it("says when nothing ran yet, and still lists the tools the model sees", async () => {
    setup([])
    expect(await screen.findByText(/no tool calls yet/i)).toBeTruthy()
    expect(await screen.findByText(/tools the model sees \(2\)/i)).toBeTruthy()
    expect(screen.getByText("Read a file.")).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("Open the plot_network definition"))
    expect(openTabs()).toEqual([{ kind: "knowledge", sessionId: "s1", path: "tools/plot_network" }])
  })

  it("always offers the instructions, and opens them as a knowledge tab", async () => {
    setup([assistant("m1", [call("run_shell", { command: "ls" })])])
    const user = userEvent.setup()
    await user.click(await screen.findByTitle("Open the instructions"))
    expect(openTabs()).toEqual([{ kind: "knowledge", sessionId: "s1", path: "instructions" }])
  })

  it("lists knowledge documents first and opens one with its query", async () => {
    setup([
      assistant("m1", [
        call("get_topic_card", { topic_id: "capacity-expansion" }),
        call("query_policy", { country: "DE", table: "targets", year: 2030 }),
        call("read_artifact", { name: "specs.yaml" }),
      ]),
    ])
    expect(await screen.findByText(/knowledge \(2\)/i)).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getAllByTitle("Open topics/capacity-expansion")[0])
    await user.click(screen.getAllByTitle("Open policy/DE/targets?year=2030")[0])
    expect(openTabs()).toEqual([
      { kind: "knowledge", sessionId: "s1", path: "topics/capacity-expansion" },
      { kind: "knowledge", sessionId: "s1", path: "policy/DE/targets", query: "year=2030" },
    ])
  })
})

describe("ContextPanel call detail", () => {
  /** A call with a plain id, the shape the call route is addressed by. */
  const stored = (id: string, name: string, args: Record<string, unknown>): Part => ({
    type: "tool-call",
    id,
    name,
    args,
    summary: "ok",
  })
  const detail = (id: string, name: string, args: Record<string, unknown>, result: unknown) =>
    http.route(
      `/api/v1/agent/sessions/s1/calls/${id}`,
      { id, message_id: "m1", name, args, summary: "ok", agent: null, parent_id: null, result },
      200,
    )

  it("unfolds a call to its arguments and the whole stored result, fetched on demand", async () => {
    const brief = { topic: { id: "capacity-expansion" }, data_quality: { flags: ["x".repeat(400)] } }
    const args = { question: "expansion in Europe", countries: "all" }
    setup([assistant("m1", [stored("fc_1", "scope_question", args)])])
    detail("fc_1", "scope_question", args, brief)
    expect(await screen.findByText(/calls \(1\)/i)).toBeTruthy()
    // Nothing fetched and nothing shown until the row unfolds.
    expect(screen.queryByText("Result")).toBeNull()
    expect(http.requests.filter((r) => r.path.includes("/calls/"))).toHaveLength(0)

    const user = userEvent.setup()
    await user.click(screen.getByLabelText("Show call #1"))
    expect(screen.getByText("Arguments")).toBeTruthy()
    expect(screen.getByText(/"countries": "all"/)).toBeTruthy()
    expect(await screen.findByText("Result")).toBeTruthy()
    // The full result, past the 200-character preview the list carries.
    expect(screen.getByText(/"x{400}"/)).toBeTruthy()
    expect(screen.getByText(/"id": "capacity-expansion"/)).toBeTruthy()

    await user.click(screen.getByLabelText("Hide call #1"))
    expect(screen.queryByText("Result")).toBeNull()
  })

  it("unfolds a call that opens nothing when its row is clicked, and says when no result was stored", async () => {
    setup([assistant("m1", [stored("c1", "run_shell", { command: "git status" })])])
    detail("c1", "run_shell", { command: "git status" }, null)
    expect(await screen.findByText(/calls \(1\)/i)).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("run_shell: git status"))
    expect(await screen.findByText(/no result stored/i)).toBeTruthy()
    expect(openTabs()).toEqual([])
  })

  it("renders a string result as it is", async () => {
    setup([assistant("m1", [stored("c2", "read_file", { path: "Snakefile" })])])
    detail("c2", "read_file", { path: "Snakefile" }, "rule all:\n    input: 'results/out.txt'")
    expect(await screen.findByText(/calls \(1\)/i)).toBeTruthy()
    const user = userEvent.setup()
    // The chevron unfolds without opening the file the row points at.
    await user.click(screen.getByLabelText("Show call #1"))
    expect(await screen.findByText(/input: 'results\/out.txt'/)).toBeTruthy()
    expect(openTabs()).toEqual([])
  })
})

describe("ContextPanel with subagents", () => {
  it("indents a subagent's call under the call that dispatched it, badged with its name", async () => {
    setup([
      assistant("m1", [
        { type: "tool-call", id: "p1", name: "plot_network", args: { request: "fleet map" }, summary: "ok" },
        {
          type: "tool-call",
          id: "n1",
          name: "render_card",
          args: { plot_id: "network_map" },
          summary: "ok",
          agent: "network_analyst",
          parent_id: "p1",
        },
      ]),
    ])
    expect(await screen.findByText(/calls \(2\)/i)).toBeTruthy()
    expect(screen.getByTitle("call #1: plot_network")).toBeTruthy()
    expect(screen.getByTitle("call #2: render_card (network_analyst)")).toBeTruthy()
    expect(screen.getByTitle("made by the Network analyst subagent").textContent).toBe("Network analyst")
    expect(screen.getByTitle("dispatched the Network analyst subagent").textContent).toContain("dispatched Network analyst")
    const nested = screen.getByTitle("render_card: network_map")
    expect(nested.className).toContain("pl-6")
    expect(screen.getByTitle("plot_network: fleet map").className).not.toContain("pl-6")
  })

  it("folds each subagent to its name, unfolding to its instructions and tools as knowledge tabs", async () => {
    setup([])
    expect(await screen.findByText(/subagents \(1\)/i)).toBeTruthy()
    expect(screen.getByText("Network analyst")).toBeTruthy()
    expect(screen.queryByText("List the plot cards.")).toBeNull()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("Show the Network analyst tools"))
    expect(screen.getByTitle("Hide the Network analyst tools").getAttribute("aria-expanded")).toBe("true")
    expect(screen.getByText("List the plot cards.")).toBeTruthy()
    await user.click(screen.getByTitle("Open the Network analyst instructions"))
    await user.click(screen.getByTitle("Open the Network analyst render_card definition"))
    expect(openTabs()).toEqual([
      { kind: "knowledge", sessionId: "s1", path: "subagents/network_analyst/instructions" },
      { kind: "knowledge", sessionId: "s1", path: "subagents/network_analyst/tools/render_card" },
    ])
  })
})
