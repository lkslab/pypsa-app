/**
 * A report is authored rather than uploaded, so deleting one destroys work that
 * cannot be recreated from a file. These tests hold the confirm step in place —
 * before it existed, both call sites deleted straight from a dropdown item.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useTabStore } from "@/stores/tabs"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { DeleteReportConfirm } from "./confirms"

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useTabStore.persist?.clearStorage?.()
  useTabStore.setState(useTabStore.getInitialState())
})

const setup = () => {
  const onOpenChange = vi.fn()
  const Wrapper = wrapper(testQueryClient())
  render(
    <Wrapper>
      <DeleteReportConfirm
        request={{ kind: "deleteReport", id: "r1", label: "Belgium 2040" }}
        onOpenChange={onOpenChange}
      />
    </Wrapper>,
  )
  return { onOpenChange }
}

const deleted = () => http.requests.find((r) => r.method === "DELETE")

describe("DeleteReportConfirm", () => {
  it("names the report it is about to delete", () => {
    setup()
    expect(screen.getByText("Delete report?")).toBeInTheDocument()
    expect(screen.getByText(/Belgium 2040/)).toBeInTheDocument()
  })

  it("says the attached networks survive", () => {
    setup()
    expect(screen.getByText(/networks it reads stay/i)).toBeInTheDocument()
  })

  it("deletes only once confirmed", async () => {
    setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete" }))
    await waitFor(() => expect(deleted()).toBeDefined())
    expect(deleted()?.path).toBe("/api/v1/reports/r1")
  })

  it("sends nothing on cancel", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))
    expect(deleted()).toBeUndefined()
    expect(onOpenChange.mock.calls[0]?.[0]).toBe(false)
  })

  it("closes the deleted report's tab", async () => {
    useTabStore.getState().open({ kind: "report", reportId: "r1" })
    setup()
    await userEvent.click(screen.getByRole("button", { name: "Delete" }))

    await waitFor(() => {
      const open = useTabStore.getState().groups.flatMap((g) => g.entries.map((e) => e.key))
      expect(open.some((k) => k.includes("r1"))).toBe(false)
    })
  })
})
