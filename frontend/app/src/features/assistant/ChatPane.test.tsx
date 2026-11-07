/** ChatPane tests: ChatPane.test.tsx. */
import { act, screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { RUN } from "@/test/query-harness"
import {
  assistantMessage,
  runMonitor,
  setFill,
  settled,
  setup,
  source,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane", () => {
  it("shows the composer for the session it was given", async () => {
    setup()
    expect(await screen.findByPlaceholderText(/ask/i)).toBeTruthy()
  })

  it("renders the monitor card from the view's monitors, and drops it on a monitors frame", async () => {
    setup({
      view: { monitors: [runMonitor()] },
      runs: [{ ...RUN, id: "run-1", status: "RUNNING", configfile: "cfg.yaml" }],
    })

    await screen.findByText("cfg.yaml")
    await settled()
    act(() => source().emit({ event: "monitors", monitors: [] }))

    await waitFor(() => expect(screen.queryByText("cfg.yaml")).toBeNull())
  })
})

describe("ChatPane empty session", () => {
  it("shows just the composer and log, no hero heading or footer, at both widths", async () => {
    setup({ messages: [] })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })

  it("carries no hero heading or footer in the wide pane either", async () => {
    setup({ messages: [], fill: true })

    await screen.findByPlaceholderText(/ask/i)
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByText(/where would you like to start/i)).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane autofocus", () => {
  it("focuses the composer on mount when filling", async () => {
    setup({ messages: [], fill: true })

    const box = await screen.findByPlaceholderText(/ask/i)
    await waitFor(() => expect(box).toHaveFocus())
  })

  it("leaves the composer unfocused in the side pane", async () => {
    setup({ messages: [] })

    expect(await screen.findByPlaceholderText(/ask/i)).not.toHaveFocus()
  })
})

describe("ChatPane conversation", () => {
  it("renders the log with a docked composer for a session with turns, no hero", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
      fill: true,
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    expect(screen.queryByRole("heading", { name: "Where would you like to start?" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
  })
})

describe("ChatPane composer focus", () => {
  it("focuses the composer when fill flips on for an already-mounted pane", async () => {
    setup({ fill: false })
    const box = await screen.findByPlaceholderText(/ask/i)
    expect(document.activeElement).not.toBe(box)
    act(() => setFill(true))
    await waitFor(() => expect(document.activeElement).toBe(box))
  })
})
