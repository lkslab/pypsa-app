/**
 * The dialog is self-contained (fetches its own report doc off `reportId`,
 * like every other app dialog), so this exercises it directly rather than
 * through `AppDialogs`. `Harness` mirrors `AppDialogs`' own conditional
 * render, `open?.kind === "swapNetwork" && (...)`, so closing the dialog
 * unmounts it the same way, which is what flushes the debounced save.
 */
import { useState } from "react"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { NetworkResponse, ReportResponse } from "@/lib/api/client"
import { LIST_META, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { SwapNetworkDialog } from "./SwapNetworkDialog"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const report = (partial: Partial<ReportResponse> = {}): ReportResponse => ({
  id: "r1",
  name: "Overview",
  markdown: '::plot{kind="capacity" network="n1"}',
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  project_id: "p1",
  effective_role: "owner",
  ...partial,
})

const network = (id: string, name: string): NetworkResponse => ({
  id,
  filename: `${name}.nc`,
  name,
  created_at: "2026-01-01T00:00:00Z",
  project_id: "p1",
  effective_role: "editor",
  record_missing: false,
})

function Harness({ reportId }: { reportId: string }) {
  const [show, setShow] = useState(true)
  return show ? (
    <SwapNetworkDialog reportId={reportId} open onOpenChange={(o) => !o && setShow(false)} />
  ) : null
}

function renderDialog(reportId = "r1") {
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  render(
    <Wrapper>
      <Harness reportId={reportId} />
    </Wrapper>,
  )
}

beforeEach(() => {
  http = stubFetch()
})

describe("SwapNetworkDialog", () => {
  it("preselects the sole referenced network and applies the swap", async () => {
    http.route("/api/v1/reports/r1", report())
    http.route("/api/v1/networks/", {
      data: [network("n1", "Base"), network("n2", "Scenario B")],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    renderDialog()

    // The sole referenced network resolves to its name and is preselected.
    await waitFor(() => expect(screen.getByRole("combobox", { name: "From network" })).toHaveTextContent("Base"))

    const applyButton = screen.getByRole("button", { name: "Swap" })
    expect(applyButton).toBeDisabled()

    await userEvent.click(screen.getByRole("combobox", { name: "To network" }))
    await userEvent.click(await screen.findByRole("option", { name: "Scenario B" }))
    expect(applyButton).not.toBeDisabled()

    await userEvent.click(applyButton)

    await waitFor(() => {
      const put = http.requests.find((r) => r.method === "PUT" && r.path === "/api/v1/reports/r1")
      expect(put).toBeTruthy()
      const body = put?.body as { markdown: string }
      expect(body.markdown).toContain('network="n2"')
      expect(body.markdown).not.toContain('network="n1"')
    })
  })

  it("shows the raw id when the referenced network isn't in the project's list, and resolves it by direct lookup", async () => {
    http.route("/api/v1/reports/r1", report({ markdown: '::plot{kind="capacity" network="foreign"}' }))
    http.route("/api/v1/networks/", { data: [], meta: LIST_META })
    http.route("/api/v1/networks/foreign", network("foreign", "Foreign Net"))
    renderDialog()

    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "From network" })).toHaveTextContent("Foreign Net"),
    )
  })
})
