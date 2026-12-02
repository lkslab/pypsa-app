/**
 * A seam test for the composer over the query harness, with a `fetch` stub
 * whose compose/sim-reply routes answer real `text/event-stream` bodies (the
 * harness's raw-`Response` route branch) instead of JSON.
 */
import { MemoryRouter, Route, Routes, useLocation } from "react-router"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { QueryClientProvider } from "@tanstack/react-query"
import { PERSONA, TURN, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import type { SessionOpener } from "@/lib/api/queries"
import type { Turn } from "@/lib/api/client"
import { Composer } from "./Composer"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** An SSE `Response` from a list of (event, data) frames, for the harness's
 * raw-`Response` route branch. Each frame is enqueued from its own `pull` a
 * tick apart (a real timer, not just a microtask) so a test can observe an
 * intermediate frame's effect before the stream finishes. A `hold` promise
 * keeps the last frame back until the test resolves it. */
function sseResponse(frames: { event: string; data: unknown }[], hold?: Promise<void>): Response {
  const encoder = new TextEncoder()
  let index = 0
  const body = new ReadableStream<Uint8Array>({
    async pull(controller) {
      if (index >= frames.length) {
        controller.close()
        return
      }
      const { event, data } = frames[index]
      index += 1
      if (hold && index === frames.length) await hold
      await new Promise((resolve) => setTimeout(resolve, 20))
      controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`))
    },
  })
  return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } })
}

function renderComposer(opener?: SessionOpener, selectedTurn?: Turn) {
  const Wrapper = wrapper(testQueryClient(), ["/sessions/s1"])
  render(
    <Wrapper>
      <Routes>
        <Route
          path="/sessions/:id"
          element={<Composer sessionId="s1" opener={opener} selectedTurn={selectedTurn} />}
        />
      </Routes>
    </Wrapper>,
  )
}

/** Renders the composer plus a probe that surfaces the current router
 * location's state, for asserting an opener clears it once sent. */
function renderComposerWithLocationProbe(opener: SessionOpener) {
  const client = testQueryClient()
  render(
    <MemoryRouter initialEntries={[{ pathname: "/sessions/s1", state: { opener } }]}>
      <QueryClientProvider client={client}>
        <Routes>
          <Route
            path="/sessions/:id"
            element={
              <>
                <Composer sessionId="s1" opener={opener} />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location-state">{location.state ? JSON.stringify(location.state) : "none"}</div>
}

describe("Composer", () => {
  it("sends typed text as the user and disables until the stream ends", async () => {
    const user = userEvent.setup()
    let release!: () => void
    const hold = new Promise<void>((resolve) => {
      release = resolve
    })
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/compose",
      sseResponse(
        [
          { event: "message", data: { message_id: "m2" } },
          { event: "end", data: {} },
        ],
        hold,
      ),
    )

    renderComposer()

    const textarea = screen.getByRole("textbox")
    await user.type(textarea, "hello there")
    await user.click(screen.getByRole("button", { name: /send as user/i }))

    await waitFor(() => expect(textarea).toBeDisabled())

    await waitFor(() => {
      const composeRequest = http.requests.find((r) => r.path === "/api/sessions/s1/compose")
      expect(composeRequest?.body).toEqual({ content: "hello there" })
    })

    release()
    await waitFor(() => expect(textarea).not.toBeDisabled())
  })

  it("lets the sim answer with the selected persona", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/sim-reply",
      sseResponse([
        { event: "sim", data: { text: "the sim's reply", tokens: { input_tokens: 10, output_tokens: 4 } } },
        { event: "message", data: { message_id: "m3" } },
        { event: "end", data: {} },
      ]),
    )

    renderComposer()

    await waitFor(() => expect(screen.getByRole("button", { name: /let the sim answer/i })).not.toBeDisabled())
    await user.click(screen.getByRole("button", { name: /let the sim answer/i }))

    await waitFor(() => {
      const simRequest = http.requests.find((r) => r.path === "/api/sessions/s1/sim-reply")
      expect(simRequest?.body).toEqual({ persona: PERSONA.key })
    })

    expect(await screen.findByDisplayValue("the sim's reply")).toBeInTheDocument()

    await waitFor(() => expect(screen.getByRole("button", { name: /let the sim answer/i })).not.toBeDisabled())
  })

  it("auto-sends a text opener once on mount and clears the router state", async () => {
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/compose",
      sseResponse([
        { event: "message", data: { message_id: "m2" } },
        { event: "end", data: {} },
      ]),
    )

    renderComposerWithLocationProbe({ kind: "text", text: "let's talk wind capacity" })

    await waitFor(() => {
      const composeRequest = http.requests.find((r) => r.path === "/api/sessions/s1/compose")
      expect(composeRequest?.body).toEqual({ content: "let's talk wind capacity" })
    })

    expect(http.requests.filter((r) => r.path === "/api/sessions/s1/compose")).toHaveLength(1)
    await waitFor(() => expect(screen.getByTestId("location-state")).toHaveTextContent("none"))
  })

  it("shows an inline error and keeps the typed text when compose fails", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/compose",
      new Response(JSON.stringify({ detail: "unknown session" }), {
        status: 404,
        headers: { "content-type": "application/json" },
      }),
    )

    renderComposer()

    const textarea = screen.getByRole("textbox")
    await user.type(textarea, "hello there")
    await user.click(screen.getByRole("button", { name: /send as user/i }))

    expect(await screen.findByText("unknown session")).toBeInTheDocument()
    await waitFor(() => expect(textarea).toHaveValue("hello there"))
    await waitFor(() => expect(textarea).not.toBeDisabled())
  })

  it("shows a mid-stream error frame without restoring the typed text", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/compose",
      sseResponse([
        { event: "message", data: { message_id: "m2" } },
        { event: "error", data: { detail: "app unreachable" } },
        { event: "end", data: {} },
      ]),
    )

    renderComposer()

    const textarea = screen.getByRole("textbox")
    await user.type(textarea, "hello there")
    await user.click(screen.getByRole("button", { name: /send as user/i }))

    expect(await screen.findByText("app unreachable")).toBeInTheDocument()
    await waitFor(() => expect(textarea).not.toBeDisabled())
    // The message already posted (the `message` frame arrived) before the mid-
    // stream failure, so restoring the typed text would invite a duplicate send.
    expect(textarea).toHaveValue("")
  })

  it("shows the selected turn's usage, not just the latest one's", async () => {
    const latestTurn: Turn = {
      ...TURN,
      message_id: "m2",
      usage: { ...TURN.usage, input_tokens: 999, output_tokens: 888 },
      wall_ms: 5000,
    }
    http.route("/api/sessions/s1/turns", [TURN, latestTurn])
    http.route("/api/personas", [PERSONA])

    renderComposer(undefined, TURN)

    expect(await screen.findByText("turn 1 · 100 in · 50 out · 1.2s")).toBeInTheDocument()
  })

  it("shows the busy spinner on the sim button, not send, during a sim hand-off", async () => {
    http.route("/api/sessions/s1/turns", [])
    http.route("/api/personas", [PERSONA])
    http.route(
      "/api/sessions/s1/sim-reply",
      sseResponse([
        { event: "sim", data: { text: "the sim's reply", tokens: {} } },
        { event: "message", data: { message_id: "m2" } },
        { event: "end", data: {} },
      ]),
    )

    renderComposer()

    await waitFor(() => expect(screen.getByRole("button", { name: /let the sim answer/i })).not.toBeDisabled())

    // A synchronous `fireEvent.click` (unlike `userEvent.click`'s own async
    // event sequencing) flushes exactly the state the click handler set
    // before returning, so this reliably lands in the pre-`sim`-frame
    // window - the mock's first frame only lands after a real timer delay.
    fireEvent.click(screen.getByRole("button", { name: /let the sim answer/i }))

    const sendButton = screen.getByRole("button", { name: /send as user/i })
    const simButton = screen.getByRole("button", { name: /let the sim answer/i })
    expect(sendButton.querySelector(".animate-spin")).toBeNull()
    expect(simButton.querySelector(".animate-spin")).not.toBeNull()

    await waitFor(() => expect(simButton).not.toBeDisabled())
  })
})
