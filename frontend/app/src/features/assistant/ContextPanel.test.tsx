/**
 * The context view lists what the session's agent read and wrote, from the tool
 * calls in its messages, and opens each as a file tab of the active project.
 */
import { render, screen } from "@testing-library/react"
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

const setup = (messages: AgentMessage[]) => {
  http.route(MESSAGES_PATH, messages)
  http.route(`/api/v1/projects/${PROJECT_ID}/contents`, EMPTY_CONTENTS)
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
        call("read_artifact", { name: "report.md" }),
      ]),
      assistant("m2", [
        call("edit_file", {
          path: "config/config.yaml",
          old_string: "a",
          new_string: "b",
        }),
      ]),
    ])
    expect(await screen.findByText("config/config.yaml")).toBeTruthy()
    expect(screen.getByText("read ×1, written ×1")).toBeTruthy()
    expect(screen.getByText(/project files \(1\)/i)).toBeTruthy()
    expect(screen.getByText(/session artifacts \(1\)/i)).toBeTruthy()
    expect(screen.getByText("report.md")).toBeTruthy()
  })

  it("opens a workdir file as a file tab, and an artifact with its session", async () => {
    setup([
      assistant("m1", [call("read_file", { path: "Snakefile" }), call("write_artifact", { name: "tracker.yaml" })]),
    ])
    const user = userEvent.setup()
    await user.click(await screen.findByTitle("Open Snakefile"))
    expect(openTabs()).toEqual([{ kind: "file", path: "Snakefile" }])
    await user.click(screen.getByTitle("Open tracker.yaml"))
    expect(openTabs()).toEqual([
      { kind: "file", path: "Snakefile" },
      { kind: "file", path: "tracker.yaml", sessionId: "s1" },
    ])
  })

  it("says when nothing is attributable and counts opaque calls", async () => {
    setup([assistant("m1", [call("run_shell", { command: "cat Snakefile" })])])
    expect(await screen.findByText(/no files read or written yet/i)).toBeTruthy()
    expect(screen.getByText(/1 shell, python or snakemake call ran/i)).toBeTruthy()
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
        call("read_artifact", { name: "report.md" }),
      ]),
    ])
    expect(await screen.findByText(/knowledge \(2\)/i)).toBeTruthy()
    const user = userEvent.setup()
    await user.click(screen.getByTitle("Open pypsa-eur/topics/capacity-expansion"))
    await user.click(screen.getByTitle("Open policy/DE/targets?year=2030"))
    expect(openTabs()).toEqual([
      { kind: "knowledge", sessionId: "s1", path: "pypsa-eur/topics/capacity-expansion" },
      { kind: "knowledge", sessionId: "s1", path: "policy/DE/targets", query: "year=2030" },
    ])
  })
})
