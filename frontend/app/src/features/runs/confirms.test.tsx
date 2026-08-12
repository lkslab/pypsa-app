/**
 * Making a run public is the one visibility change that cannot be undone
 * retroactively — whoever read it has read it. The confirm is what stands between
 * a stray menu click and that, so the wiring from confirm to PATCH is pinned here.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { PublishRunConfirm } from "./confirms"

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
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(patched()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })
})
