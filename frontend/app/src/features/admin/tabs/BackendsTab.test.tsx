/** The admin backends list: name/active/created/access columns, skeleton rows while pending, the row menu and the empty copy. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { BackendResponse } from "@/lib/api/types"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/stores/dialogs"
import { BackendsTab } from "./BackendsTab"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.getState().close()
})

const backend = (id: string, allowlist: string[] = [], isActive = true): BackendResponse => ({
  id,
  name: `backend-${id}`,
  is_active: isActive,
  allowlist_user_ids: allowlist,
  created_at: "2026-01-01T00:00:00Z",
})

describe("BackendsTab", () => {
  it("lists name, active state and access: All members for an empty allowlist, N users otherwise", async () => {
    http.route("/api/v1/admin/backends", [backend("b1", []), backend("b2", ["u1", "u2"], false)])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("backend-b1")).toBeInTheDocument()
    expect(screen.getByText("backend-b2")).toBeInTheDocument()
    expect(screen.getAllByText("Active")).toHaveLength(2) // header and the one active badge
    expect(screen.getByText("Inactive")).toBeInTheDocument()
    expect(screen.getByText("All members")).toBeInTheDocument()
    expect(screen.getByText("2 users")).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Created" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Name" })).toBeInTheDocument()
  })

  it("renders skeleton rows while the list is pending", () => {
    http.route("/api/v1/admin/backends", () => new Promise<never>(() => {}))
    const { container } = renderApp(<BackendsTab />, { stub: http })
    expect(container.querySelectorAll("tbody tr").length).toBeGreaterThan(0)
    expect(screen.queryByText(/No backends configured/)).not.toBeInTheDocument()
  })

  it("raises the allowlist dialog from the row menu", async () => {
    http.route("/api/v1/admin/backends", [backend("b1")])
    renderApp(<BackendsTab />, { stub: http })
    await screen.findByText("backend-b1")
    await userEvent.click(screen.getByRole("button", { name: "Backend actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /edit access/i }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "backend-allowlist",
      id: "b1",
      label: "backend-b1",
    })
  })

  it("shows the empty copy when no backend is configured", async () => {
    http.route("/api/v1/admin/backends", [])
    renderApp(<BackendsTab />, { stub: http })
    expect(
      await screen.findByText("No backends configured. Add one in the server configuration."),
    ).toBeInTheDocument()
  })
})
