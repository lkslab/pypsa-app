/**
 * The confirm is thin, which is the point: the dialog store carries the subject
 * and the admin flag, and this component's whole job is turning that into the
 * right call. Rendered here so the flag reaching the wrong endpoint — deleting
 * from the owner surface when the admin surface was meant, or the reverse —
 * fails a test rather than a user's network.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { groupsOf, useTabStore } from "@/stores/tabs"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteNetworkConfirm, PublishNetworkConfirm } from "./confirms"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
  useTabStore.getState().setActiveProject("p1")
})

const setup = (admin?: boolean) => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <DeleteNetworkConfirm
        request={{ kind: "deleteNetwork", id: "n1", label: "grid.nc", admin }}
        onOpenChange={onOpenChange}
      />
    </Wrapper>,
  )
  return { onOpenChange }
}

const deleted = () => http.requests.find((r) => r.method === "DELETE")

/** The stored file goes with the row, so the name has to be typed out first. */
const confirmDelete = async () => {
  await userEvent.type(screen.getByRole("textbox"), "grid.nc")
  await userEvent.click(screen.getByRole("button", { name: /delete network/i }))
}

describe("DeleteNetworkConfirm", () => {
  it("names the network it is about to delete", () => {
    setup()
    expect(screen.getByText("Delete network?")).toBeInTheDocument()
    expect(screen.getAllByText(/grid\.nc/).length).toBeGreaterThan(0)
  })

  it("holds the delete until the network's name is typed", async () => {
    setup()
    const confirm = screen.getByRole("button", { name: /delete network/i })
    expect(confirm).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), "grid")
    expect(confirm).toBeDisabled()

    await userEvent.type(screen.getByRole("textbox"), ".nc")
    await waitFor(() => expect(confirm).toBeEnabled())
  })

  it("deletes through the owner endpoint by default", async () => {
    setup()
    await confirmDelete()
    await waitFor(() => expect(deleted()).toBeDefined())
    expect(deleted()?.path).toBe("/api/v1/networks/n1")
  })

  it("deletes through the admin endpoint when the request carries the flag", async () => {
    setup(true)
    await confirmDelete()
    await waitFor(() => expect(deleted()).toBeDefined())
    expect(deleted()?.path).toBe("/api/v1/admin/networks/n1")
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Keep network" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("closes the deleted network's tab", async () => {
    useTabStore.getState().open({ kind: "network", networkId: "n1" })
    setup()
    await confirmDelete()

    await waitFor(() => {
      const open = groupsOf(useTabStore.getState()).flatMap((g) => g.entries.map((e) => e.key))
      expect(open.some((k) => k.includes("n1"))).toBe(false)
    })
  })
})

describe("PublishNetworkConfirm", () => {
  const publish = () => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <PublishNetworkConfirm
          request={{ kind: "publishNetwork", id: "n1", label: "grid.nc" }}
          onOpenChange={onOpenChange}
        />
      </Wrapper>,
    )
    return { onOpenChange }
  }

  const patched = () => http.requests.find((r) => r.method === "PATCH")

  it("widens access only once confirmed", async () => {
    const { onOpenChange } = publish()
    expect(screen.getByText("Make network public?")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Make public" }))

    await waitFor(() => expect(patched()).toBeDefined())
    expect(patched()).toMatchObject({ path: "/api/v1/networks/n1", body: { visibility: "public" } })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = publish()
    await userEvent.click(screen.getByRole("button", { name: "Keep private" }))
    expect(patched()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})
