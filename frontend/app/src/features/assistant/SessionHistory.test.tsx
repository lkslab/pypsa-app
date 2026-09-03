/**
 * The full session history view, in place of the old flyout. Sessions grouped
 * by age with a search box, each row renamed inline or deleted in place, plus a
 * back action and a Start chat action the panel wires to session creation.
 */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { SessionHistory } from "./SessionHistory"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const ALPHA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const SESSIONS_PATH = "/api/v1/agent/sessions/"

const session = (id: string, name: string, updated_at = "2025-01-01T00:00:00Z") => ({
  id,
  name,
  model: null,
  project_id: ALPHA,
  created_at: "2025-01-01T00:00:00Z",
  updated_at,
})

const TWO = [session("s1", "Grid capacity"), session("s2", "Cost curve")]

let http: FetchStub

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
})

const renderHistory = (
  props: Partial<React.ComponentProps<typeof SessionHistory>> = {},
) => {
  const Wrapper = wrapper(testQueryClient())
  return render(
    <Wrapper>
      <SessionHistory
        projectId={ALPHA}
        onBack={props.onBack ?? vi.fn()}
        onNewChat={props.onNewChat ?? vi.fn()}
        onPick={props.onPick ?? vi.fn()}
        {...props}
      />
    </Wrapper>,
  )
}

describe("SessionHistory", () => {
  it("lists the project's sessions with their age", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()

    const row = await screen.findByRole("button", { name: "Cost curve" })
    expect(within(row).getByText(/ago/)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Grid capacity" })).toBeInTheDocument()
  })

  it("groups sessions by age under fixed headings", async () => {
    http.route(SESSIONS_PATH, [
      session("s1", "Fresh idea", new Date().toISOString()),
      session("s2", "Old thread", "2020-01-01T00:00:00Z"),
    ])
    renderHistory()

    await screen.findByRole("button", { name: "Fresh idea" })
    expect(screen.getByText("Today")).toBeInTheDocument()
    expect(screen.getByText("Older")).toBeInTheDocument()
  })

  it("narrows the list as the search is typed", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()
    await screen.findByRole("button", { name: "Cost curve" })

    await userEvent.type(screen.getByRole("textbox", { name: "Search sessions" }), "cost")

    expect(screen.getByRole("button", { name: "Cost curve" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Grid capacity" })).not.toBeInTheDocument()
  })

  it("hands a picked session back to the caller", async () => {
    http.route(SESSIONS_PATH, TWO)
    const onPick = vi.fn()
    renderHistory({ onPick })

    await userEvent.click(await screen.findByRole("button", { name: "Cost curve" }))

    expect(onPick).toHaveBeenCalledWith("s2")
  })

  it("calls back and new-chat from the header", async () => {
    http.route(SESSIONS_PATH, TWO)
    const onBack = vi.fn()
    const onNewChat = vi.fn()
    renderHistory({ onBack, onNewChat })

    await userEvent.click(await screen.findByRole("button", { name: "Back to chat" }))
    await userEvent.click(screen.getByRole("button", { name: "Start chat" }))

    expect(onBack).toHaveBeenCalledOnce()
    expect(onNewChat).toHaveBeenCalledOnce()
  })

  it("renames a session with a PATCH and shows the new name", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()
    await screen.findByRole("button", { name: "Cost curve" })

    await userEvent.click(screen.getByRole("button", { name: "Rename Cost curve" }))
    const input = screen.getByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Levelised cost")
    http.route(SESSIONS_PATH, [TWO[0], session("s2", "Levelised cost")])
    await userEvent.keyboard("{Enter}")

    await waitFor(() => {
      const patch = http.requests.find(
        (r) => r.method === "PATCH" && r.path === "/api/v1/agent/sessions/s2",
      )
      expect(patch?.body).toEqual({ name: "Levelised cost" })
    })
    expect(await screen.findByRole("button", { name: "Levelised cost" })).toBeInTheDocument()
  })

  it("drops an empty rename without sending a PATCH", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()
    await screen.findByRole("button", { name: "Cost curve" })

    await userEvent.click(screen.getByRole("button", { name: "Rename Cost curve" }))
    await userEvent.clear(screen.getByRole("textbox", { name: "Session name" }))
    await userEvent.keyboard("{Enter}")

    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
    expect(await screen.findByRole("button", { name: "Cost curve" })).toBeInTheDocument()
  })

  it("cancels a rename on Escape and keeps the row", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()
    await screen.findByRole("button", { name: "Cost curve" })

    await userEvent.click(screen.getByRole("button", { name: "Rename Cost curve" }))
    const input = screen.getByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Changed my mind")
    await userEvent.keyboard("{Escape}")

    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
    expect(await screen.findByRole("button", { name: "Cost curve" })).toBeInTheDocument()
  })

  it("deletes a session with a DELETE and drops its row", async () => {
    http.route(SESSIONS_PATH, TWO)
    renderHistory()
    await screen.findByRole("button", { name: "Cost curve" })

    http.route(SESSIONS_PATH, [TWO[0]])
    await userEvent.click(screen.getByRole("button", { name: "Delete Cost curve" }))

    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "DELETE" && r.path === "/api/v1/agent/sessions/s2"),
      ).toBe(true),
    )
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Cost curve" })).not.toBeInTheDocument(),
    )
    expect(screen.getByRole("button", { name: "Grid capacity" })).toBeInTheDocument()
  })
})
