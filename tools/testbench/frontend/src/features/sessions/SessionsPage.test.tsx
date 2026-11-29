/**
 * A seam test for the Sessions page over the query harness. Rows render from
 * routed SessionRows, the batch filter re-requests with `?batch=`, and the
 * New session dialog posts project/model/instructions and navigates to the
 * new session with the opener in router state.
 */
import { Route, Routes, useLocation, useParams } from "react-router"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  PERSONA,
  SESSION_ROW,
  stubFetch,
  testQueryClient,
  wrapper,
  type FetchStub,
} from "@/test/query-harness"
import type { SessionOpener } from "@/lib/api/queries"
import { SessionsPage } from "./SessionsPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** Renders the page at `/`, with a route probe at `/sessions/:sessionId` that
 * surfaces the id and the router state a create navigates with. */
function SessionProbe() {
  const { sessionId } = useParams<{ sessionId: string }>()
  const location = useLocation()
  const opener = (location.state as { opener?: SessionOpener } | null)?.opener
  return <div data-testid="session-probe">{`${sessionId ?? ""}:${opener ? JSON.stringify(opener) : "none"}`}</div>
}

function renderPage() {
  const Wrapper = wrapper(testQueryClient(), ["/"])
  render(
    <Wrapper>
      <Routes>
        <Route path="/" element={<SessionsPage />} />
        <Route path="/sessions/:sessionId" element={<SessionProbe />} />
      </Routes>
    </Wrapper>,
  )
}

describe("SessionsPage", () => {
  it("renders rows with name, status, turns and token columns", async () => {
    http.route("/api/sessions", [
      { ...SESSION_ROW, status: "active" },
      {
        ...SESSION_ROW,
        id: "s2",
        name: null,
        status: null,
        turns: 7,
        input_tokens: 1500,
        output_tokens: 2_500_000,
        batch: "eval-2026-09-01",
      },
    ])

    renderPage()

    expect(await screen.findByText("session one")).toBeInTheDocument()
    expect(screen.getByText("s2")).toBeInTheDocument()
    expect(screen.getByText("ad hoc")).toBeInTheDocument()
    expect(screen.getByText("7")).toBeInTheDocument()
    expect(screen.getByText("1.5k/2.5M")).toBeInTheDocument()
    expect(screen.getByText("eval-2026-09-01")).toBeInTheDocument()
  })

  it("shows a short owner hash prefix with the full hash in a title", async () => {
    http.route("/api/sessions", [
      { ...SESSION_ROW, owner_hash: "0123456789abcdef0123456789abcdef" },
      { ...SESSION_ROW, id: "s2", name: "no owner" },
    ])

    renderPage()

    const owner = await screen.findByText("01234567")
    expect(owner).toHaveAttribute("title", "0123456789abcdef0123456789abcdef")
    expect(screen.getByRole("columnheader", { name: "Owner" })).toBeInTheDocument()
  })

  it("re-requests with ?batch= when the batch filter is set", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [
      SESSION_ROW,
      { ...SESSION_ROW, id: "s2", batch: "eval-2026-09-01" },
    ])

    renderPage()
    await screen.findAllByText("session one")

    await user.click(screen.getByRole("combobox", { name: "Batch" }))
    await user.click(await screen.findByRole("option", { name: "eval-2026-09-01" }))

    await waitFor(() => expect(http.last()?.url).toContain("batch=eval-2026-09-01"))
  })

  it("posts project, model and instructions, then navigates with the opener", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [])
    http.route("/api/projects", [{ id: "p1", name: "Project One" }])
    http.route("/api/models", { agent: "assistant", models: ["model-a", "model-b"] })
    http.route("/api/personas", [PERSONA])

    renderPage()
    await screen.findByText(/no sessions yet/i)

    await user.click(screen.getByRole("button", { name: /new session/i }))

    await user.click(screen.getByRole("combobox", { name: "Project" }))
    await user.click(await screen.findByRole("option", { name: "Project One" }))

    await user.click(screen.getByRole("combobox", { name: "Model" }))
    await user.click(await screen.findByRole("option", { name: "model-b" }))

    await user.type(screen.getByLabelText(/instructions/i), "Focus on offshore wind.")

    await user.click(screen.getByRole("tab", { name: /type it/i }))
    await user.type(screen.getByPlaceholderText(/what should the session open with/i), "Let's explore wind capacity.")

    http.reply(
      {
        id: "new-session-id",
        name: null,
        model: "model-b",
        project_id: "p1",
        created_at: null,
        updated_at: null,
        known_to_app: true,
        turns: 0,
        input_tokens: 0,
        output_tokens: 0,
        last_span_at: null,
        last_activity: null,
        batch: null,
        interview: null,
        status: null,
      },
      201,
    )
    await user.click(screen.getByRole("button", { name: /start session/i }))

    const probe = await screen.findByTestId("session-probe")
    expect(within(probe).getByText(/new-session-id/)).toBeInTheDocument()
    expect(probe.textContent).toContain(
      JSON.stringify({ kind: "text", text: "Let's explore wind capacity." }),
    )

    const created = http.requests.find((r) => r.method === "POST" && r.path === "/api/sessions")
    expect(created?.body).toEqual({
      project_id: "p1",
      model: "model-b",
      instructions: "Focus on offshore wind.",
    })
  })

  it("surfaces a lookup failure instead of silently showing empty Selects", async () => {
    const user = userEvent.setup()
    http.route("/api/sessions", [])
    http.route("/api/projects", { detail: "app unreachable" }, 502)
    http.route("/api/models", { agent: "assistant", models: ["model-a"] })
    http.route("/api/personas", [PERSONA])

    renderPage()
    await screen.findByText(/no sessions yet/i)

    await user.click(screen.getByRole("button", { name: /new session/i }))

    expect(await screen.findByText("app unreachable")).toBeInTheDocument()
  })
})
