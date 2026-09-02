/**
 * EditServiceAccountBackendsDialog's Save is a re-scope, not a create, so sending
 * it with nothing changed would be a write with no effect. What is pinned here is
 * that the button stays disabled until the toggled set actually differs from what
 * the account already has.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { EditServiceAccountBackendsDialog } from "./dialogs"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const REQUEST = { kind: "editServiceAccountBackends" as const, id: "sa1", label: "ci-runner", backendIds: ["b1"] }

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/admin/backends", [
    { id: "b1", name: "cluster-a" },
    { id: "b2", name: "cluster-b" },
  ])
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <EditServiceAccountBackendsDialog request={REQUEST} open onOpenChange={onOpenChange} />
    </Wrapper>,
  )
  return { onOpenChange }
}

const save = () => screen.getByRole("button", { name: "Save" })

describe("EditServiceAccountBackendsDialog", () => {
  it("disables Save until the selection changes from the saved one", async () => {
    setup()
    await screen.findByRole("button", { name: "cluster-a" })
    expect(save()).toBeDisabled()

    await userEvent.click(screen.getByRole("button", { name: "cluster-b" }))
    expect(save()).toBeEnabled()

    // Landing back on the saved backend gates it shut again.
    await userEvent.click(screen.getByRole("button", { name: "cluster-a" }))
    expect(save()).toBeDisabled()
  })

  it("closes via Cancel without saving anything", async () => {
    const { onOpenChange } = setup()
    await screen.findByRole("button", { name: "cluster-a" })

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))

    expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything())
    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "PUT")).toBe(false),
    )
  })
})
