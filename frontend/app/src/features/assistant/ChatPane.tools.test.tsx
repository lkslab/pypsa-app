/** ChatPane tests: ChatPane.tools.test.tsx. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import {
  type TestMessage,
  assistantMessage,
  setup,
  streamingMessage,
  toolCall,
  installChatPaneLifecycle,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane tool calls", () => {
  const toolMessage = assistantMessage({
    parts: {
      version: 1,
      parts: [
        {
          type: "tool-call",
          id: "t1",
          name: "list_networks",
          args: { limit: 5 },
          summary: "3 networks",
        },
      ],
    },
  })

  const twoToolMessage = (overrides: Record<string, unknown> = {}) =>
    assistantMessage({
      parts: {
        version: 1,
        parts: [
          { type: "text", text: "Two networks." },
          {
            type: "tool-call",
            id: "t1",
            name: "list_networks",
            args: { limit: 5 },
            summary: "3 networks",
          },
          {
            type: "tool-call",
            id: "t2",
            name: "get_statistics",
            args: { metric: "capacity" },
            summary: "12 GW",
          },
        ],
      },
      ...overrides,
    })

  it("folds tool calls away until the group and the call are opened", async () => {
    setup({ messages: [toolMessage] })

    const group = await screen.findByText("Tools used (1)")
    expect(screen.queryByText("list_networks")).toBeNull()

    await userEvent.click(group)
    const entry = await screen.findByText("list_networks")
    expect(screen.queryByText(/"limit": 5/)).toBeNull()

    await userEvent.click(entry)
    expect(await screen.findByText(/"limit": 5/)).toBeTruthy()
    expect(screen.getByText("3 networks")).toBeTruthy()
  })

  it("renders each open call as a task step", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await screen.findByText("Tools used (2)"))
    await screen.findByText("list_networks")
    expect(document.querySelectorAll('[data-slot="ai-task-item"]').length).toBe(2)
  })

  it("gathers every call of a turn into one collapsed group", async () => {
    setup({ messages: [twoToolMessage()] })

    expect(await screen.findByText("Tools used (2)")).toBeTruthy()
    expect(screen.queryByText(/arguments/i)).toBeNull()
  })

  it("lists both calls once the group is open and their arguments once a call is", async () => {
    setup({ messages: [twoToolMessage()] })

    await userEvent.click(await screen.findByText("Tools used (2)"))
    expect(await screen.findByText("list_networks")).toBeTruthy()
    expect(screen.getByText("get_statistics")).toBeTruthy()

    await userEvent.click(screen.getByText("get_statistics"))
    expect(await screen.findByText(/"metric": "capacity"/)).toBeTruthy()
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
  })

  it("counts the streamed calls in the tools group while the turn is still streaming", async () => {
    ScriptedEventSource.script = [
      {
        event: "part",
        message_id: "m2",
        index: 0,
        part: toolCall("t1", "list_networks", { limit: 5 }),
      },
      {
        event: "part",
        message_id: "m2",
        index: 1,
        part: toolCall("t2", "get_statistics", { metric: "capacity" }),
      },
    ]
    setup({ messages: [streamingMessage] })

    await screen.findByText("Tools used (2)")
    // The group stays collapsed, so the arguments are a click away.
    expect(screen.queryByText(/"limit": 5/)).toBeNull()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
  })
})

describe("ChatPane tool state", () => {
  const emptyToolTurn = (status: TestMessage["status"]) =>
    assistantMessage({
      status,
      parts: {
        version: 1,
        parts: [{ type: "tool-call", id: "t1", name: "write_report", args: {}, summary: "" }],
      },
    })

  const entryState = () =>
    document.querySelector(`[data-slot="ai-tool-entry"] [data-state]`)?.getAttribute("data-state")

  /** The entries only exist once the group is open. */
  const openGroup = async () => {
    await userEvent.click(await screen.findByText("Tools used (1)"))
    expect(await screen.findByText("write_report")).toBeTruthy()
  }

  it("counts a summary-less call as done once the turn has completed", async () => {
    setup({ messages: [emptyToolTurn("complete")] })
    await openGroup()

    expect(entryState()).toBe("done")
  })

  it("leaves a summary-less call incomplete when the turn was stopped", async () => {
    setup({ messages: [emptyToolTurn("cancelled")] })
    await openGroup()

    expect(entryState()).toBe("incomplete")
  })
})
