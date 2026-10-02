/**
 * Exercises the dialog wired the way `ReportEditor` actually wires it: one
 * `useReportDoc` instance is both what's on screen and what `plotNetworks`/
 * `swap` are bound to (see `stores/dialogs.ts`'s `swapNetwork` request and
 * `ReportEditor`'s More menu). `Harness` mirrors that plus `AppDialogs`' own
 * conditional render, so confirming lands on the exact live editor, not a
 * second, detached one. Undo reverts it, and the tab's existing autosave
 * debounce persists it, no bespoke save path of the dialog's own.
 */
import { useState } from "react"
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { Editor } from "@tiptap/core"
import type { NetworkResponse, ReportResponse } from "@/lib/api/client"
import { LIST_META, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { editorMarkdown } from "./doc/editor"
import { plotNetworks, swapPlotNetwork } from "./swap-network"
import { SwapNetworkDialog } from "./SwapNetworkDialog"
import { useReportDoc } from "./use-report-doc"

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

const puts = () => http.requests.filter((r) => r.method === "PUT")

/**
 * The report's own live editor, exactly as `ReportEditor` holds it, plus the
 * dialog wired the way its More menu wires it (`plotNetworks`/`swap` bound to
 * that same editor). `onOpenChange` unmounts the dialog on close, the same
 * conditional render `AppDialogs` uses.
 */
function Harness({ reportId }: { reportId: string }) {
  const { editor, report: doc } = useReportDoc(reportId, "solo")
  const [show, setShow] = useState(true)
  if (!editor || !doc) return null
  return (
    <>
      <div data-testid="live-markdown">{editorMarkdown(editor)}</div>
      {show && (
        <SwapNetworkDialog
          projectId={doc.project_id}
          plotNetworks={plotNetworks(editor)}
          swap={(from, to) => swapPlotNetwork(editor, from, to)}
          open
          onOpenChange={(o) => !o && setShow(false)}
        />
      )}
    </>
  )
}

function renderHarness(reportId = "r1") {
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

describe("SwapNetworkDialog, wired to the report's live editor", () => {
  it("preselects the sole referenced network and applies the swap", async () => {
    http.route("/api/v1/reports/r1", report())
    http.route("/api/v1/networks/", {
      data: [network("n1", "Base"), network("n2", "Scenario B")],
      meta: { ...LIST_META, count: 2, total: 2 },
    })
    renderHarness()

    await waitFor(() => expect(screen.getByRole("combobox", { name: "From network" })).toHaveTextContent("Base"))

    const applyButton = screen.getByRole("button", { name: "Swap network" })
    expect(applyButton).toBeDisabled()

    await userEvent.click(screen.getByRole("combobox", { name: "To network" }))
    await userEvent.click(await screen.findByRole("option", { name: "Scenario B" }))
    expect(applyButton).not.toBeDisabled()

    await userEvent.click(applyButton)

    // Lands on the exact editor the page renders, not a detached copy.
    await waitFor(() => expect(screen.getByTestId("live-markdown")).toHaveTextContent('network="n2"'))
    expect(screen.getByTestId("live-markdown")).not.toHaveTextContent('network="n1"')

    // The report's own existing autosave debounce is what persists it - one
    // PUT, from the live instance, not a second save path of the dialog's own.
    await waitFor(
      () => {
        expect(puts()).toHaveLength(1)
        const body = puts()[0]?.body as { markdown: string }
        expect(body.markdown).toContain('network="n2"')
        expect(body.markdown).not.toContain('network="n1"')
      },
      { timeout: 2000 },
    )

    // One transaction, so Ctrl+Z reverts it in a single undo step.
    act(() => {
      const globals = globalThis as { __reportEditor?: Editor }
      globals.__reportEditor?.commands.undo()
    })
    await waitFor(() => expect(screen.getByTestId("live-markdown")).toHaveTextContent('network="n1"'))
  })

  it("shows the raw id when the referenced network isn't in the project's list, and resolves it by direct lookup", async () => {
    http.route("/api/v1/reports/r1", report({ markdown: '::plot{kind="capacity" network="foreign"}' }))
    http.route("/api/v1/networks/", { data: [], meta: LIST_META })
    http.route("/api/v1/networks/foreign", network("foreign", "Foreign Net"))
    renderHarness()

    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "From network" })).toHaveTextContent("Foreign Net"),
    )
  })
})
