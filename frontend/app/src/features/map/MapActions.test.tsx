/** The map actions a mount puts in the pill's slot. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { ChartPill } from "@/features/charts"
import type { Board, ChartRenderResponse } from "@/lib/api/types"
import { PROJECT, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { clearUnseen, useTabStore, useUnseenMap } from "@/workspace"
import { MapActions } from "./MapActions"

vi.mock("./MapDialog", () => ({
  default: ({ open, title }: { open: boolean; title: string }) =>
    open ? <div role="dialog" aria-label={title} /> : null,
}))

const modules = import.meta.glob<ChartRenderResponse>("@/features/charts/gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixture = (name: string): ChartRenderResponse => {
  const hit = Object.entries(modules).find(([file]) => file.endsWith(`/${name}.json`))
  if (!hit) throw new Error(`no fixture ${name}`)
  return hit[1]
}

const board = (payload?: ChartRenderResponse): Board => ({
  figures: payload
    ? [
        {
          entry_id: "e1",
          title: "Wind",
          gist: null,
          origin: "added",
          slug: null,
          // Same content, keys in another order.
          definition: JSON.parse(
            JSON.stringify(Object.fromEntries(Object.entries(payload.definition).reverse())),
          ),
        },
      ]
    : [],
  hidden: [],
  name: "Map",
  scope_id: "p1",
  scope_kind: "map",
  skipped: [],
  version: "v1",
})

function Unseen() {
  const unseen = useUnseenMap()
  return (
    <output data-testid="unseen">
      {Object.entries(unseen)
        .map(([key, ids]) => `${key}=${ids.join(",")}`)
        .join(";")}
    </output>
  )
}

let http: FetchStub

const mapEntry = () =>
  useTabStore.getState().projects.p1?.groups[0].entries.find((e) => e.key === "map:p1")

function setup(
  name: string,
  held?: ChartRenderResponse,
  role: "viewer" | "editor" = "editor",
  withAdd = true,
) {
  http.route("/api/v1/projects/p1", { ...PROJECT, effective_role: role })
  http.route("/api/v1/projects/p1/boards/map", board(held))
  const payload = fixture(name)
  http.route("/api/v1/projects/p1/boards/map/entries", board(payload))
  http.route("/api/v1/projects/p1/boards/map/entries/e1", board())
  renderApp(
    <>
      <Unseen />
      <ChartPill
        inRow={false}
        widthValue="full"
        onWidth={vi.fn()}
        actions={{
          chart: null,
          payload,
          title: "Wind",
          mapActions: (
            <MapActions
              payload={payload}
              title="Wind"
              add={withAdd ? { projectId: "p1", caption: "Chat" } : undefined}
            />
          ),
        }}
      />
    </>,
    { stub: http },
  )
  return payload
}

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  clearUnseen("map:p1", "layers")
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: { groups: [{ id: "g1", entries: [], activeKey: null }], focusedGroupId: "g1" },
    },
  })
  http = stubFetch()
})

describe("MapActions", () => {
  it.each(["grid.cells", "geometry.choropleth", "capacity_map.capacity_map"])(
    "renders both actions for %s",
    async (name) => {
      setup(name)
      expect(await screen.findByRole("button", { name: "Add to map" })).toBeInTheDocument()
      expect(screen.getByRole("button", { name: "Open on map" })).toBeInTheDocument()
    },
  )

  it("renders nothing for a statistics payload", async () => {
    setup("statistics.bar")
    await screen.findByRole("button", { name: "Fullscreen" })
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
  })

  it("renders only Open on map without add", async () => {
    setup("grid.cells", undefined, "editor", false)
    expect(await screen.findByRole("button", { name: "Open on map" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })

  it("opens the dialog titled with the chart", async () => {
    setup("grid.cells")
    await userEvent.click(await screen.findByRole("button", { name: "Open on map" }))
    expect(await screen.findByRole("dialog", { name: "Wind" })).toBeInTheDocument()
  })

  it("is pressed when the board holds a deep-equal definition", async () => {
    setup("grid.cells", fixture("grid.cells"))
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Add to map" })).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
    )
  })

  it("posts the place body with title and caption, and opens the tab unseen", async () => {
    const payload = setup("grid.cells")
    const button = await screen.findByRole("button", { name: "Add to map" })
    await waitFor(() => expect(button).toBeEnabled())
    expect(button).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(button)
    await waitFor(() => expect(http.requests.some((r) => r.method === "POST")).toBe(true))
    const post = http.requests.find((r) => r.method === "POST")!
    expect(post.body).toEqual({
      definition: payload.definition,
      title: "Wind",
      caption: "Chat",
    })
    await waitFor(() => expect(mapEntry()).toBeDefined())
    expect(screen.getByTestId("unseen")).toHaveTextContent("map:p1=layers")
  })

  it("deletes the entry when pressed", async () => {
    setup("grid.cells", fixture("grid.cells"))
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Add to map" })).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
    )
    await userEvent.click(screen.getByRole("button", { name: "Add to map" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "DELETE")).toBe(true))
    expect(http.requests.find((r) => r.method === "DELETE")!.path).toContain("/entries/e1")
  })

  it("is disabled for a viewer", async () => {
    setup("grid.cells", undefined, "viewer")
    await waitFor(() => expect(screen.getByRole("button", { name: "Add to map" })).toBeDisabled())
  })
})
