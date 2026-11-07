/** ChatPane tests: ChatPane.versions.test.tsx. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import {
  MESSAGES_PATH,
  type TestMessage,
  assistantMessage,
  http,
  isSend,
  settled,
  setup,
  source,
  streamingMessage,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane regenerate and versions", () => {
  const REGENERATE = `${MESSAGES_PATH}/a2/regenerate`
  const ACTIVE = `${MESSAGES_PATH}/a2/active-version`
  const reply = (id: string, text: string, over: Partial<TestMessage> = {}) =>
    assistantMessage({
      id,
      parts: { version: 1, parts: [{ type: "text", text }] },
      ...over,
    })
  /** Leaves matching requests unanswered, so their mutation stays pending. */
  const hangRequests = (match: (r: Request) => boolean) => {
    const real = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      return match(request) ? new Promise<Response>(() => {}) : real(input, init)
    })
  }
  const thread = (last: Partial<TestMessage> = {}) => [
    userMessage("First question", { id: "u1" }),
    reply("a1", "First answer", { prompt_id: "u1" }),
    userMessage("Second question", { id: "u2" }),
    reply("a2", "Second answer", { prompt_id: "u2", ...last }),
  ]

  it("offers Regenerate only on the last completed reply", async () => {
    setup({ messages: thread() })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Regenerate" })).toHaveLength(1)
  })

  it("regenerates the last reply and shows the new one once its frame replaces the old by prompt_id", async () => {
    http.route(REGENERATE, { message_id: "a3" })
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === REGENERATE)).toBe(true),
    )
    expect(http.requests.some(isSend)).toBe(false)

    // The new reply replaces the shown one for the same prompt, queued and live.
    act(() =>
      source().emit({
        event: "message",
        message: assistantMessage({ id: "a3", status: "queued", prompt_id: "u2" }),
      }),
    )
    await waitFor(() => expect(screen.queryByText("Second answer")).toBeNull())
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.getByText("First answer")).toBeTruthy()

    act(() => source().emit({ event: "text-delta", message_id: "a3", delta: "Third answer" }))
    expect(await screen.findByText("Third answer")).toBeTruthy()
  })

  it("hides Regenerate, disables the arrows and locks the composer while a regenerate is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && r.url.endsWith("/regenerate"))

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
    expect(screen.getByPlaceholderText("Ask about your networks…")).toBeDisabled()
  })

  it("hides Regenerate and disables the arrows while a send is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && new URL(r.url).pathname === MESSAGES_PATH)
    await userEvent.type(screen.getByPlaceholderText("Ask about your networks…"), "Hi{Enter}")

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
  })

  it("keeps the arrows mounted but disabled while a version switch is pending", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    hangRequests((r) => r.method === "PUT" && r.url.endsWith("/active-version"))
    await userEvent.click(await screen.findByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled(),
    )
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
  })

  it("steps to the previous version with a PUT and shows the reply its frame swaps in", async () => {
    http.route(ACTIVE, null, 204)
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    expect(await screen.findByText("2/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PUT" && r.path === ACTIVE)?.body).toEqual({
        index: 1,
      }),
    )
    act(() =>
      source().emit({
        event: "message",
        message: reply("a2b", "Older answer", {
          prompt_id: "u2",
          version_index: 1,
          version_count: 2,
        }),
      }),
    )

    expect(await screen.findByText("Older answer")).toBeTruthy()
    expect(screen.queryByText("Second answer")).toBeNull()
    expect(screen.getByText("1/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
  })

  it("shows no arrows on a frozen reply", async () => {
    setup({
      messages: [...thread(), userMessage("Third question", { id: "u3" })],
    })

    expect(await screen.findByText("Third question")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
  })

  it("hides Regenerate and arrows while a turn streams", async () => {
    setup({
      messages: [
        ...thread({ version_index: 2, version_count: 2 }),
        userMessage("Third", { id: "u3" }),
        streamingMessage,
      ],
    })

    await screen.findByRole("button", { name: "Stop" })
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
  })
})
