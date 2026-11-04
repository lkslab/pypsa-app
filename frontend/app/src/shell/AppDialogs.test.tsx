/**
 * A dialog whose first read fails shows the error inside a dialog that closes
 * the store entry, not in the app layout.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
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

    const [message] = await screen.findAllByText("Project unavailable")
    expect(message.closest('[role="dialog"]')).not.toBeNull()

    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(useDialogStore.getState().open).toBeNull())
  })
})
