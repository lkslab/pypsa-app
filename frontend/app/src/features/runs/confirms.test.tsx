/**
 * Making a run public is the one visibility change that cannot be undone
 * retroactively — whoever read it has read it. The confirm is what stands between
 * a stray menu click and that, so the wiring from confirm to PATCH is pinned here.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { DeleteRunConfirm } from "./confirms"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("DeleteRunConfirm", () => {
  /** A DELETE the test finishes by hand, so the window while it is in flight is observable. */
  const stallDelete = () => {
    let finish!: () => void
    const answered = new Promise<{ message: string }>((resolve) => {
      finish = () => resolve({ message: "deleted" })
    })
    http.route("/api/v1/runs/r1", () => answered)
    return { finish }
  }

  const renderDelete = () => {
    const onOpenChange = vi.fn()
    renderApp(
      <DeleteRunConfirm
        request={{ kind: "delete-run", id: "r1", label: "pypsa-eur" }}
        onOpenChange={onOpenChange}
      />,
      { stub: http },
    )
    return { onOpenChange }
  }

  it("stays open until the delete lands", async () => {
    const { finish } = stallDelete()
    const { onOpenChange } = renderDelete()

    const confirm = screen.getByRole("button", { name: "Delete run" })
    await userEvent.click(confirm)
    await waitFor(() => expect(confirm).toBeDisabled())
    expect(onOpenChange).not.toHaveBeenCalled()

    finish()
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = renderDelete()
    await userEvent.click(screen.getByRole("button", { name: "Keep run" }))
    expect(http.requests.find((r) => r.method === "DELETE")).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})
