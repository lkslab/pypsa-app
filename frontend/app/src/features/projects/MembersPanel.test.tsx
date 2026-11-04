/**
 * The membership panel: an owner sees per-row controls and an add row, anyone
 * else sees a read-only list. The add row itself has two shapes, since it must
 * still work with the substring lookup switched off instance-wide.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { ProjectResponse, UserPublicResponse } from "@/lib/api/types"
import { ME, apiRequests, renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { MembersPanel } from "./MembersPanel"

const PROJECT_ID = "p1"

const PROJECT: ProjectResponse = {
  id: PROJECT_ID,
  name: "Nordics",
  description: null,
  effective_role: "owner",
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const ALICE: UserPublicResponse = { id: "u1", username: "alice", avatar_url: null }
const BOB: UserPublicResponse = { id: "u2", username: "bob", avatar_url: null }
const CAROL: UserPublicResponse = { id: "u3", username: "carol", avatar_url: null }

const MEMBERS = {
  data: [
    { created_at: "2026-01-01T00:00:00Z", role: "owner" as const, user: ALICE },
    { created_at: "2026-01-02T00:00:00Z", role: "viewer" as const, user: BOB },
  ],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const renderPanel = (project: ProjectResponse = PROJECT, memberLookup = true) => {
  http.route(`/api/v1/projects/${PROJECT_ID}/members`, MEMBERS)
  renderApp(<MembersPanel project={project} />, {
    stub: http,
    auth: { me: ME, version: { sharing: { instance_visible: true, member_lookup: memberLookup } } },
  })
}

describe("MembersPanel roles", () => {
  it("gives an owner a role select and a remove button per row", async () => {
    renderPanel()
    await screen.findByText("alice")
    expect(screen.getByRole("combobox", { name: "Role for alice" })).toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Role for bob" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Remove alice" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Remove bob" })).toBeInTheDocument()
  })

  it("shows a viewer only role badges, no controls", async () => {
    renderPanel({ ...PROJECT, effective_role: "viewer" })
    await screen.findByText("alice")
    expect(screen.getByText("Owner")).toBeInTheDocument()
    expect(screen.getByText("Viewer")).toBeInTheDocument()
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /remove/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
  })

  it("marks the viewer's own row with a You badge, beside their role", async () => {
    // ME is alice (u1), whose row carries the owner role.
    renderPanel({ ...PROJECT, effective_role: "viewer" })
    const alice = (await screen.findByText("alice")).closest("li")!
    const bob = screen.getByText("bob").closest("li")!
    // The badge needs the viewer, read after the version settles.
    expect(await within(alice).findByText("You")).toBeInTheDocument()
    expect(within(alice).getByText("Owner")).toBeInTheDocument()
    expect(within(bob).queryByText("You")).not.toBeInTheDocument()
  })

  it("offers Owner as a selectable role, never disabled", async () => {
    renderPanel()
    await screen.findByText("bob")

    await userEvent.click(screen.getByRole("combobox", { name: "Role for bob" }))
    const owner = await screen.findByRole("option", { name: "Owner" })
    expect(owner).not.toHaveAttribute("aria-disabled")
  })

  it("changes a role via PATCH and removes a member via DELETE", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/u2`, (request) =>
      request.method === "PATCH" ? { ...MEMBERS.data[1], role: "editor" } : null,
    )
    renderPanel()
    await screen.findByText("bob")

    await userEvent.click(screen.getByRole("combobox", { name: "Role for bob" }))
    await userEvent.click(await screen.findByRole("option", { name: "Editor" }))
    await waitFor(() => {
      const patch = apiRequests(http).find(
        (r) => r.method === "PATCH" && r.path === `/api/v1/projects/${PROJECT_ID}/members/u2`,
      )
      expect(patch?.body).toEqual({ role: "editor" })
    })

    await userEvent.click(screen.getByRole("button", { name: "Remove bob" }))
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PROJECT_ID}/members/u2`,
        ),
      ).toBe(true),
    )
  })
})

describe("MembersPanel add flow with lookup on", () => {
  it("searches past two characters, and adding a picked user POSTs user_id and role", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/lookup`, (request) => {
      const q = new URL(request.url).searchParams.get("q") ?? ""
      return { data: q.length >= 2 ? [CAROL] : [] }
    })
    renderPanel(PROJECT, true)
    await screen.findByText("alice")

    await userEvent.click(screen.getByRole("combobox", { name: "Add member" }))
    const search = await screen.findByPlaceholderText("Search…")
    await userEvent.type(search, "ca")

    await waitFor(() => {
      const lookup = apiRequests(http).find(
        (r) => r.method === "GET" && r.path === `/api/v1/projects/${PROJECT_ID}/members/lookup`,
      )
      expect(lookup && new URL(lookup.url).searchParams.get("q")).toBe("ca")
    })

    await userEvent.click(await screen.findByRole("option", { name: "carol" }))
    await userEvent.click(screen.getByRole("button", { name: "Add member" }))

    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === `/api/v1/projects/${PROJECT_ID}/members`,
      )
      expect(post?.body).toEqual({ user_id: "u3", role: "viewer" })
    })
  })
})

describe("MembersPanel add flow with lookup off", () => {
  it("resolves the exact text on Add and posts the single match", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/lookup`, { data: [CAROL] })
    renderPanel(PROJECT, false)
    await screen.findByText("alice")

    const input = screen.getByLabelText("Username or email")
    await userEvent.type(input, "carol")
    await userEvent.click(screen.getByRole("button", { name: "Add member" }))

    await waitFor(() => {
      const lookups = apiRequests(http).filter(
        (r) => r.method === "GET" && r.path === `/api/v1/projects/${PROJECT_ID}/members/lookup`,
      )
      expect(lookups).toHaveLength(1)
      expect(new URL(lookups[0]!.url).searchParams.get("q")).toBe("carol")
    })
    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === `/api/v1/projects/${PROJECT_ID}/members`,
      )
      expect(post?.body).toEqual({ user_id: "u3", role: "viewer" })
    })
  })

  it("toasts an API error and posts nothing when the exact lookup request fails", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/lookup`, { detail: "Boom" }, 500)
    renderPanel(PROJECT, false)
    await screen.findByText("alice")

    const input = screen.getByLabelText("Username or email")
    await userEvent.type(input, "carol")
    await userEvent.click(screen.getByRole("button", { name: "Add member" }))

    await waitFor(() =>
      expect(toasts()).toContainEqual(expect.objectContaining({ kind: "error", message: "Boom" })),
    )
    expect(
      apiRequests(http).some(
        (r) => r.method === "POST" && r.path === `/api/v1/projects/${PROJECT_ID}/members`,
      ),
    ).toBe(false)
  })

  it("toasts and posts nothing when the exact lookup finds no one", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/lookup`, { data: [] })
    renderPanel(PROJECT, false)
    await screen.findByText("alice")

    const input = screen.getByLabelText("Username or email")
    await userEvent.type(input, "nobody")
    await userEvent.click(screen.getByRole("button", { name: "Add member" }))

    await waitFor(() =>
      expect(toasts()).toContainEqual(
        expect.objectContaining({ kind: "error", message: "No user with that name or email" }),
      ),
    )
    expect(
      apiRequests(http).some(
        (r) => r.method === "POST" && r.path === `/api/v1/projects/${PROJECT_ID}/members`,
      ),
    ).toBe(false)
  })
})
