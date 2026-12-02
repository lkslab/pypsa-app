/** ChatPane tests: ChatPane.turn.test.tsx. */
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { stubClipboard, type RecordedRequest } from "@/test/query-harness"
import { ScriptedEventSource, settledFrame } from "@/test/scripted-event-source"
import {
  MESSAGES_PATH,
  assistantMessage,
  eventMessage,
  http,
  isSend,
  setRestoreClipboard,
  settled,
  setup,
  source,
  streamingMessage,
  toolCall,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane turn header", () => {
  it("heads the assistant turn with the logo alone and leaves the user turn bare", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
        }),
      ],
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()

    const turns = Array.from(document.querySelectorAll('[data-slot="ai-message"]'))
    expect(turns.some((t) => t.textContent?.includes("Assistant"))).toBe(false)
    const user = turns.find((t) => t.getAttribute("data-from") === "user")!
    const assistant = turns.find((t) => t.getAttribute("data-from") === "assistant")!
    expect(assistant.querySelector('[data-slot="logo-bars"]')).not.toBeNull()
    expect(user.querySelector('[data-slot="logo-bars"]')).toBeNull()
    expect(user.querySelector('[data-slot="ai-message-content"]')).toHaveClass("bg-primary/10")
  })
})

describe("ChatPane live turn", () => {
  const logo = () => document.querySelector('[data-slot="thinking-logo"]')!

  it("pulses the logo until the turn has something to show, then spins it once", async () => {
    setup({ messages: [streamingMessage] })
    await settled()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    act(() => source().emit({ event: "text-delta", message_id: "m2", delta: "Two networks." }))
    // The text and the spin start together.
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()
    expect(logo()).toHaveClass("animate-logo-spin")

    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })

  it("finishes the spin after the turn hands over to its persisted row", async () => {
    setup({ messages: [streamingMessage] })
    await settled()

    act(() => {
      source().emit({ event: "text-delta", message_id: "m2", delta: "Done." })
      source().emit(
        settledFrame("m2", "complete", {
          parts: { version: 1, parts: [{ type: "text", text: "Done." }] },
        }),
      )
    })
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).toBeNull())
    expect(await screen.findByText("Done.")).toBeTruthy()
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    // Still mid-spin, a remount would have snapped it to rest.
    expect(logo()).toHaveClass("animate-logo-spin")
    fireEvent.animationEnd(logo())
    expect(logo()).not.toHaveClass("animate-logo-spin")
  })
})

describe("ChatPane persisted turn states", () => {
  it("keeps the stopped treatment on a cancelled message after a reload", async () => {
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
  })

  const REGENERATE_PATH = (id: string) => `${MESSAGES_PATH}/${id}/regenerate`
  const isRegenerate = (id: string) => (r: RecordedRequest) =>
    r.method === "POST" && r.path === REGENERATE_PATH(id)

  it("retries a failed last reply through regenerate, never re-posting the user text", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          status: "error",
          parts: { version: 1, parts: [{ type: "text", text: "I started to" }] },
        }),
      ],
    })

    expect(await screen.findByText(/something went wrong/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("gives no Retry to a failed reply that is not the last", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        assistantMessage({ id: "a1", status: "error" }),
        userMessage("Second question", { id: "u2" }),
        assistantMessage({
          id: "a2",
          parts: { version: 1, parts: [{ type: "text", text: "Second answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getByText(/something went wrong/i)).toBeTruthy()
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
  })

  it("retries an interrupted last reply through regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Optimise the grid"),
        assistantMessage({
          status: "interrupted",
          parts: { version: 1, parts: [{ type: "text", text: "Working on it" }] },
        }),
      ],
    })

    expect(await screen.findByText(/interrupted by a server restart/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("retries an interrupted resume turn too", async () => {
    http.route(REGENERATE_PATH("a2"), { message_id: "a3" }, 200)
    setup({
      messages: [eventMessage(), assistantMessage({ id: "a2", status: "interrupted" })],
    })

    await userEvent.click(await screen.findByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("a2"))).toBe(true))
  })

  it("shows Retry on a cancelled last reply, wired to regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Go"),
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Stopped")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
  })

  it("settles a streaming reply as stopped when its cancelled frame lands", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", message_id: "m2", delta: "Partial" }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    expect(await screen.findByText("Partial")).toBeTruthy()
    act(() =>
      source().emit(
        settledFrame("m2", "cancelled", {
          parts: { version: 1, parts: [{ type: "text", text: "Partial, saved" }] },
        }),
      ),
    )

    expect(await screen.findByText("Partial, saved")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("shows the failure's own text on a reply its error frame settles", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })

    act(() => {
      source().emit(
        settledFrame("m2", "error", { failure: { kind: "timeout", message: "Turn timed out" } }),
      )
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("Turn timed out")).toBeTruthy()
    expect(screen.queryByText(/something went wrong/i)).toBeNull()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
  })

  it("keeps Retry and the provider's text for a provider 5xx", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })
    act(() => {
      source().emit(
        settledFrame("m2", "error", {
          failure: { kind: "provider", message: "The model provider is unavailable.", status: 503 },
        }),
      )
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("The model provider is unavailable.")).toBeTruthy()
    expect(screen.queryByText(/model settings/i)).toBeNull()
  })

  describe("a provider refusal of the model settings", () => {
    const REFUSAL = "status_code: 400, model_name: gpt-x, body: {'error': 'no such model'}"
    const refusal = { kind: "provider" as const, message: REFUSAL, status: 400 }

    const failTurn = async (modelManagement?: "admin_page") => {
      setup({
        messages: [userMessage("hi"), streamingMessage],
        modelManagement,
      })
      await screen.findByRole("button", { name: "Stop" })
      act(() => source().emit(settledFrame("m2", "error", { failure: refusal })))
      await screen.findByText(REFUSAL)
    }

    it("shows the provider's message with no Retry and links an admin to the model settings", async () => {
      await failTurn("admin_page")

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      const link = await screen.findByRole("link", { name: "Check model settings" })
      expect(link).toHaveAttribute("href", "/admin/models")
      expect(link.className).toContain("border")
      expect(link.className).not.toContain("underline")
    })

    it("tells anyone else to ask an admin, with no link", async () => {
      await failTurn()

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Check model settings" })).toBeNull()
    })

    it("renders the refusal from a reloaded view the same way", async () => {
      setup({
        messages: [userMessage("hi"), assistantMessage({ status: "error", failure: refusal })],
      })

      expect(await screen.findByText(REFUSAL)).toBeTruthy()
      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
    })
  })
})

describe("ChatPane turn controls", () => {
  const answered = assistantMessage({
    created_at: "2026-08-17T12:00:00Z",
    parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
  })

  it("footnotes the tokens a turn cost in a tooltip", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("adds the cached count to the token tooltip when tokens were reused", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340, cache_read_tokens: 900 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out / 900 cached)")).toBeTruthy()
  })

  it("leaves the cached count out of the tooltip when nothing was cached", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340, cache_read_tokens: 0 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("leaves out the token trigger when the turn has no usage recorded", async () => {
    setup({
      messages: [{ ...answered, input_tokens: null, output_tokens: null }],
    })
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Token usage" })).toBeNull()
  })

  it("shows when the turn landed and copies its text", async () => {
    const { writeText, restore } = stubClipboard()
    setRestoreClipboard(restore)
    setup({ messages: [answered] })

    expect(await screen.findByText(/17 Aug/)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Two networks.")
  })

  it("offers no copy control on a stopped turn that only ran tools", async () => {
    const call = toolCall("t1", "write_report")
    ScriptedEventSource.script = [{ event: "part", message_id: "m2", index: 0, part: call }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    await screen.findByText("Tools used (1)")
    act(() =>
      source().emit(settledFrame("m2", "cancelled", { parts: { version: 1, parts: [call] } })),
    )

    expect(await screen.findByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /copy/i })).toBeNull()
    expect(screen.getByText(/17 Aug/)).toBeTruthy()
  })

  it("copies what a stopped turn managed to write", async () => {
    const { writeText, restore } = stubClipboard()
    setRestoreClipboard(restore)
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: { version: 1, parts: [{ type: "text", text: "Half an answer" }] },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Half an answer")
  })
})
