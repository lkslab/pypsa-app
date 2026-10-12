/**
 * The Figure slash item's picker, exercised the way `slash-items.ts` wires it:
 * `insert` replaces a real editor's current block with a `figureDirective`
 * node, the same shape `SwapNetworkDialog.test.tsx` uses for `swap`.
 */
import { useState } from "react"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FigureListItemResponse } from "@/lib/api/client"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { requestNewChat } from "@/features/assistant"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { FIGURE_NAME } from "./doc/figure-node"
import { InsertFigureDialog } from "./InsertFigureDialog"

vi.mock("@/features/assistant", () => ({ requestNewChat: vi.fn() }))

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

const PROJECT_ID = "p1"
const FIGURES_ROUTE = `/api/v1/projects/${PROJECT_ID}/figures`

let http: FetchStub

function figure(partial: Partial<FigureListItemResponse> & { figure_id: string }): FigureListItemResponse {
  return {
    title: "Untitled",
    subtitle: null,
    caption: null,
    source: null,
    session_id: null,
    networks: [],
    regenerable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...partial,
  }
}

function renderDialog(opts: { onOpenChange?: (open: boolean) => void } = {}) {
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  const onOpenChange = opts.onOpenChange ?? vi.fn()
  render(
    <Wrapper>
      <InsertFigureDialog projectId={PROJECT_ID} insert={vi.fn()} open onOpenChange={onOpenChange} />
    </Wrapper>,
  )
  return { onOpenChange }
}

/** The dialog wired the way the Figure slash item wires it: `insert` replaces
 *  the current (single, empty) block of a real editor with a figure node,
 *  captured the same way `slash-items.ts`'s "figure" item captures it. */
function Harness({ onClose }: { onClose: () => void }) {
  const [editor] = useState(() => newReportEditor({ content: "", editable: true }))
  const [, forceRender] = useState(0)
  editor.off("update")
  editor.on("update", () => forceRender((n) => n + 1))

  const insert = (figureId: string) => {
    const { $from } = editor.state.selection
    const from = $from.before()
    const to = $from.after()
    editor
      .chain()
      .focus()
      .insertContentAt({ from, to }, { type: FIGURE_NAME, attrs: { id: figureId } })
      .run()
  }

  return (
    <>
      <div data-testid="live-markdown">{editorMarkdown(editor)}</div>
      <InsertFigureDialog projectId={PROJECT_ID} insert={insert} open onOpenChange={(o) => !o && onClose()} />
    </>
  )
}

function renderHarness() {
  const client = testQueryClient()
  const Wrapper = wrapper(client)
  const onClose = vi.fn()
  render(
    <Wrapper>
      <Harness onClose={onClose} />
    </Wrapper>,
  )
  return { onClose }
}

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.clearAllMocks())

describe("InsertFigureDialog", () => {
  it("renders bundles newest-updated first, with title, subtitle and a networks line", async () => {
    http.route(FIGURES_ROUTE, [
      figure({
        figure_id: "older",
        title: "Older figure",
        subtitle: "By carrier",
        networks: [
          { path: "results/networks/n1.record", missing: false },
          { path: "results/networks/n2.record", missing: false },
        ],
        updated_at: "2026-01-01T00:00:00Z",
      }),
      figure({
        figure_id: "newer",
        title: "Newer figure",
        networks: "custom",
        updated_at: "2026-06-01T00:00:00Z",
      }),
    ])
    renderDialog()

    await waitFor(() => expect(screen.getByText("Newer figure")).toBeTruthy())
    const rows = screen.getAllByRole("button").filter((el) => el.textContent?.includes("figure"))
    expect(rows).toHaveLength(2)
    // Newest first.
    expect(rows[0]?.textContent).toContain("Newer figure")
    expect(rows[0]?.textContent).toContain("custom")
    expect(rows[1]?.textContent).toContain("Older figure")
    expect(rows[1]?.textContent).toContain("By carrier")
    expect(rows[1]?.textContent).toContain("2 networks")
  })

  it("filters by title and by subtitle", async () => {
    http.route(FIGURES_ROUTE, [
      figure({ figure_id: "a", title: "Capacity mix", subtitle: "By carrier" }),
      figure({ figure_id: "b", title: "Emissions", subtitle: "Over time" }),
    ])
    renderDialog()

    await waitFor(() => expect(screen.getByText("Capacity mix")).toBeTruthy())

    await userEvent.type(screen.getByPlaceholderText(/Filter/i), "capacity")
    expect(screen.getByText("Capacity mix")).toBeTruthy()
    expect(screen.queryByText("Emissions")).toBeNull()

    await userEvent.clear(screen.getByPlaceholderText(/Filter/i))
    await userEvent.type(screen.getByPlaceholderText(/Filter/i), "over time")
    expect(screen.getByText("Emissions")).toBeTruthy()
    expect(screen.queryByText("Capacity mix")).toBeNull()
  })

  it("picking a row calls insert with the id and closes; the editor doc serializes the figure node", async () => {
    http.route(FIGURES_ROUTE, [figure({ figure_id: "f1", title: "Capacity mix" })])
    const { onClose } = renderHarness()

    await waitFor(() => expect(screen.getByText("Capacity mix")).toBeTruthy())
    await userEvent.click(screen.getByText("Capacity mix"))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByTestId("live-markdown")).toHaveTextContent('::figure{id="f1"}'))
  })

  it("shows the empty state with an Ask the assistant button that closes the dialog and requests a new chat", async () => {
    http.route(FIGURES_ROUTE, [])
    const { onOpenChange } = renderDialog()

    await waitFor(() =>
      expect(screen.getByText("No figures yet")).toBeTruthy(),
    )

    await userEvent.click(screen.getByRole("button", { name: "Ask the assistant" }))

    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(requestNewChat).toHaveBeenCalledWith(PROJECT_ID)
  })
})
