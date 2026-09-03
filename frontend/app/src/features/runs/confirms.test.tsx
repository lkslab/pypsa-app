/**
 * Making a run public is the one visibility change that cannot be undone
 * retroactively — whoever read it has read it. The confirm is what stands between
 * a stray menu click and that, so the wiring from confirm to PATCH is pinned here.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteRunConfirm, PublishRunConfirm } from "./confirms"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <PublishRunConfirm
        request={{ kind: "publishRun", id: "r1", label: "pypsa-eur" }}
        onOpenChange={onOpenChange}
      />
    </Wrapper>,
  )
  return { onOpenChange }
}

const patched = () => http.requests.find((r) => r.method === "PATCH")

describe("PublishRunConfirm", () => {
  it("names the run and widens access once confirmed", async () => {
    setup()
    expect(screen.getByText("Make run public?")).toBeInTheDocument()
    expect(screen.getByText(/pypsa-eur/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Make public" }))
    await waitFor(() => expect(patched()).toBeDefined())
    expect(patched()).toMatchObject({ path: "/api/v1/runs/r1", body: { visibility: "public" } })
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Keep private" }))
    expect(patched()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})

describe("DeleteRunConfirm", () => {
  /** A DELETE the test finishes by hand, so the window while it is in flight is observable. */
  const stallDelete = () => {
    let finish!: () => void
    const answered = new Promise<Response>((resolve) => {
      finish = () => resolve(new Response("{}", { headers: { "content-type": "application/json" } }))
    })
    vi.stubGlobal("fetch", vi.fn(() => answered))
    return { finish }
  }

  const renderDelete = () => {
    const onOpenChange = vi.fn()
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <DeleteRunConfirm
          request={{ kind: "deleteRun", id: "r1", label: "pypsa-eur" }}
          onOpenChange={onOpenChange}
        />
      </Wrapper>,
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
