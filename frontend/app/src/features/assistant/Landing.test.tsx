/**
 * The landing at `/`: the project-less composer when the assistant is ready,
 * the plain redirect to the projects list otherwise.
 */
import { screen, waitFor } from "@testing-library/react"
import { Outlet, Route, Routes, useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import { useAuth } from "@/stores/auth"
import {
  EMPTY_CONTENTS,
  LIST_META,
  ME,
  renderApp,
  stubFetch,
  VERSION,
  type FetchStub,
} from "@/test/query-harness"
import { useActiveSessions } from "./sessions"
import Landing from "./Landing"
import "@/test/jsdom-shims"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="location">{pathname + search}</div>
}

/** Stands in for the root layout, which renders nothing until the auth state has resolved. */
function AuthGate() {
  const { mode } = useAuth()
  return mode === "loading" ? null : <Outlet />
}

const setup = (extra?: (http: FetchStub) => void) => {
  http.route("/api/v1/version/", { ...VERSION, agent: "unconfigured" })
  http.route("/api/v1/auth/me", ME)
  http.route("/api/v1/agent/sessions/", [])
  http.route("/api/v1/agent/topics", [
    { id: "alpha", title: "Alpha topic", question: "What is alpha?" },
  ] satisfies components["schemas"]["TopicTile"][])
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  extra?.(http)

  renderApp(
    <>
      <Routes>
        <Route element={<AuthGate />}>
          <Route path="/" element={<Landing />} />
          <Route path="/projects" element={null} />
          <Route path="/projects/:projectId" element={null} />
        </Route>
      </Routes>
      <LocationProbe />
    </>,
    { stub: http },
  )
}

const location = () => screen.getByTestId("location").textContent

/** A minimal project row, list-endpoint shaped. */
const projectRow = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const POPULATED_PROJECT = {
  ...projectRow("p1", "Acme"),
  workflow_url: "https://github.com/PyPSA/pypsa-eur",
  workflow_sha: "0123456789abcdef",
}

describe("Landing", () => {
  afterEach(() => {
    useActiveSessions.setState({ activeSessions: {} })
  })

  it("shows the project-less composer when there are no projects and the assistant is ready", async () => {
    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
    })

    expect(
      await screen.findByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(location()).toBe("/")
  })

  it("still redirects to the projects list when a project already exists", async () => {
    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", {
        data: [projectRow("p1", "Acme")],
        meta: { ...LIST_META, total: 1, count: 1 },
      })
    })

    await waitFor(() => expect(location()).toBe("/projects"))
  })

  it("still redirects when the assistant is unconfigured, even with no projects", async () => {
    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "unconfigured" })
    })

    await waitFor(() => expect(location()).toBe("/projects"))
  })

  it("renders the boundary's error, not the composer or a redirect, when the project-list fetch errors", async () => {
    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", { detail: "Server error" }, 500)
    })

    expect(await screen.findByText("Server error", {})).toBeInTheDocument()
    expect(
      screen.queryByRole("heading", { name: "Where would you like to start?" }),
    ).not.toBeInTheDocument()
  })

  /** The refetch from the first send's own project creation must not unmount the composer mid-send. */
  it("keeps the composer mounted through the first send, handing off only once the session lands", async () => {
    const NEW_ID = "66666666-6666-6666-6666-666666666666"
    const SESSION_ID = "session-1"
    let listCalls = 0

    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", () => {
        listCalls += 1
        return listCalls === 1
          ? { data: [], meta: { ...LIST_META, total: 0 } }
          : {
              data: [projectRow(NEW_ID, "Untitled project 1")],
              meta: { ...LIST_META, total: 1, count: 1 },
            }
      })
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
      h.route(`/api/v1/projects/${NEW_ID}/networks`, { data: [] })
      h.route(`/api/v1/agent/sessions/${SESSION_ID}/messages`, () => ({}))
      h.route("/api/v1/agent/sessions/", (request) =>
        request.method === "POST"
          ? {
              id: SESSION_ID,
              name: null,
              model: "model-a",
              project_id: NEW_ID,
              monitors: [],
              created_at: "2026-01-01T00:00:00Z",
              updated_at: "2026-01-01T00:00:00Z",
            }
          : [],
      )
    })

    await screen.findByRole("heading", { name: "Where would you like to start?" })

    const gate = () => {
      let release!: () => void
      const open = new Promise<void>((resolve) => {
        release = resolve
      })
      return { open, release }
    }
    const sessionGate = gate()
    const messageGate = gate()
    let messageHeld = false
    const inner = globalThis.fetch
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        const path = new URL(request.url).pathname
        if (request.method === "POST" && path === "/api/v1/agent/sessions/") await sessionGate.open
        if (request.method === "POST" && path === `/api/v1/agent/sessions/${SESSION_ID}/messages`) {
          messageHeld = true
          await messageGate.open
        }
        return inner(input, init)
      }),
    )

    http.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner" as const,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.type(screen.getByRole("textbox"), "Let's get started")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "GET" && r.path === "/api/v1/projects/"),
      ).toHaveLength(2),
    )
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(
      screen.getByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(location()).toBe("/")
    expect(useActiveSessions.getState().activeSessions[NEW_ID]).toBeUndefined()

    sessionGate.release()

    const messagesPost = (r: { method: string; path: string }) =>
      r.method === "POST" && r.path === `/api/v1/agent/sessions/${SESSION_ID}/messages`
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
      ).toHaveLength(1),
    )
    await waitFor(() => expect(messageHeld).toBe(true))
    expect(location()).toBe("/")
    expect(useActiveSessions.getState().activeSessions[NEW_ID]).toBeUndefined()

    messageGate.release()

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`))
    expect(http.requests.find(messagesPost)?.body).toEqual({
      content: "Let's get started",
      context: { focused: null, open: [] },
    })
    expect(useActiveSessions.getState().activeSessions[NEW_ID]).toBe(SESSION_ID)
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
    ).toHaveLength(1)
  })

  it("creates the project, then a topic session, then sends an empty message for a picked tile", async () => {
    const NEW_ID = "88888888-8888-8888-8888-888888888888"
    const SESSION_ID = "session-2"
    let listCalls = 0
    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", () => {
        listCalls += 1
        return listCalls === 1
          ? { data: [], meta: { ...LIST_META, total: 0 } }
          : {
              data: [projectRow(NEW_ID, "Untitled project 1")],
              meta: { ...LIST_META, total: 1, count: 1 },
            }
      })
      h.route(`/api/v1/projects/${NEW_ID}`, {
        ...POPULATED_PROJECT,
        id: NEW_ID,
        name: "Untitled project 1",
        name_is_default: true,
      })
      h.route(`/api/v1/projects/${NEW_ID}/contents`, EMPTY_CONTENTS)
      h.route(`/api/v1/projects/${NEW_ID}/networks`, { data: [] })
      h.route(`/api/v1/agent/sessions/${SESSION_ID}/messages`, () => ({}))
      h.route("/api/v1/agent/sessions/", (request) =>
        request.method === "POST"
          ? {
              id: SESSION_ID,
              name: null,
              model: "model-a",
              project_id: NEW_ID,
              monitors: [],
              created_at: "2026-01-01T00:00:00Z",
              updated_at: "2026-01-01T00:00:00Z",
            }
          : [],
      )
    })

    const { default: userEvent } = await import("@testing-library/user-event")
    await screen.findByRole(
      "heading",
      { name: "Where would you like to start?" },
      { timeout: 5000 },
    )
    http.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner" as const,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    await userEvent.click(await screen.findByRole("button", { name: "Alpha topic" }))
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(location()).toBe(`/projects/${NEW_ID}`), { timeout: 5000 })
    const posts = http.requests.filter((r) => r.method === "POST")
    expect(posts.map((r) => r.path)).toEqual([
      "/api/v1/projects/",
      "/api/v1/agent/sessions/",
      `/api/v1/agent/sessions/${SESSION_ID}/messages`,
    ])
    expect(posts[1].body).toEqual({ project_id: NEW_ID, topic: "alpha" })
    expect(posts[2].body).toEqual({ content: "", context: { focused: null, open: [] } })
  })

  /** The project-list refetch lands before a failed session create rejects, and must not unmount the composer. */
  it("keeps the composer mounted and the typed message intact after a failed session create, and does not re-create the project on retry", async () => {
    const NEW_ID = "77777777-7777-7777-7777-777777777777"
    let listCalls = 0

    setup((h) => {
      h.route("/api/v1/version/", { ...VERSION, agent: "ready", agent_models: ["model-a"] })
      h.route("/api/v1/projects/", () => {
        listCalls += 1
        return listCalls === 1
          ? { data: [], meta: { ...LIST_META, total: 0 } }
          : {
              data: [projectRow(NEW_ID, "Untitled project 1")],
              meta: { ...LIST_META, total: 1, count: 1 },
            }
      })
      h.route("/api/v1/agent/sessions/", { detail: "Session limit reached" }, 500)
    })

    await screen.findByRole("heading", { name: "Where would you like to start?" })

    let releaseSession!: () => void
    const sessionGate = new Promise<void>((resolve) => {
      releaseSession = resolve
    })
    const inner = globalThis.fetch
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (
          request.method === "POST" &&
          new URL(request.url).pathname === "/api/v1/agent/sessions/"
        ) {
          await sessionGate
        }
        return inner(input, init)
      }),
    )

    http.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner" as const,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })

    const { default: userEvent } = await import("@testing-library/user-event")
    await userEvent.type(screen.getByRole("textbox"), "Let's get started")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "GET" && r.path === "/api/v1/projects/"),
      ).toHaveLength(2),
    )

    releaseSession()

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
      ).toHaveLength(1),
    )

    expect(
      screen.getByRole("heading", { name: "Where would you like to start?" }),
    ).toBeInTheDocument()
    expect(screen.getByRole("textbox")).toHaveValue("Let's get started")
    expect(location()).toBe("/")

    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).not.toBeDisabled())
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/"),
      ).toHaveLength(2),
    )
    expect(
      http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/"),
    ).toHaveLength(1)
  })
})
