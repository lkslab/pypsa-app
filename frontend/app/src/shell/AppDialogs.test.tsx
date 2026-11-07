/**
 * A dialog whose first read fails shows the error inside a dialog that closes
 * the store entry, not in the app layout.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { type DialogRequest, useDialogStore } from "@/stores/dialogs"
import { renderApp, stubFetch } from "@/test/query-harness"
import { AppDialogs } from "./AppDialogs"

beforeEach(() => {
  useDialogStore.setState({ open: null })
})

describe("AppDialogs", () => {
  it("renders a failed project read inside a dialog and closing it clears the store", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    const stub = stubFetch()
    stub.route("/api/v1/projects/A", { detail: "Project unavailable" }, 500)
    stub.route("/api/v1/projects/A/contents", { detail: "Project unavailable" }, 500)
    stub.route("/api/v1/projects/A/networks", { detail: "Project unavailable" }, 500)
    useDialogStore.setState({ open: { kind: "delete-project", projectId: "A" } })
    renderApp(<AppDialogs />, { stub })

    // The first test pays the cold import of the lazy dialog chunk, which can pass the 1s default.
    const [message] = await screen.findAllByText("Project unavailable", undefined, {
      timeout: 5000,
    })
    expect(message.closest('[role="dialog"]')).not.toBeNull()

    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(useDialogStore.getState().open).toBeNull())
  })

  it.each<[DialogRequest, string]>([
    [{ kind: "cancel-run", id: "r1", label: "pypsa-eur" }, "Cancel run?"],
    [{ kind: "delete-run", id: "r1", label: "pypsa-eur" }, "Delete run?"],
    [{ kind: "delete-network", projectId: "A", path: "n1", label: "grid.nc" }, "Delete network?"],
    [{ kind: "delete-user", id: "u1", label: "maggie" }, "Delete user?"],
    [{ kind: "delete-session", id: "s1", label: "Grid study" }, "Delete chat?"],
  ])("opens the confirm for a %j request", async (request, title) => {
    useDialogStore.setState({ open: request })
    renderApp(<AppDialogs />, { stub: stubFetch() })

    expect(await screen.findByRole("heading", { name: title })).toBeTruthy()
  })
})
