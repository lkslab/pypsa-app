/**
 * The Tables section for a network tab, one component's rows on `ui/table` with a
 * sticky name column and keyboard-activatable rows sharing the selection the map
 * section reads. Pins down that headers and cells agree on the visible columns, and
 * that click, Enter, and Space all write the same selection.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { TabProvider } from "@/workspace"
import { useTabStore, type TabEntry } from "@/workspace"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import type { components } from "@/lib/api/schema"
import TablesView from "./TablesView"

const NETWORK_ID = "n1"
const KEY = `network:${NETWORK_ID}`

const generatorTable = {
  component: "Generator",
  limit: 50,
  offset: 0,
  attributes: {},
  columns: ["bus", "carrier", "p_nom"],
  index: ["gen1", "gen2"],
  data: [
    ["bus1", "gas", 100],
    ["bus2", "wind", 50],
  ],
  dtypes: { bus: "object", carrier: "object", p_nom: "float64" },
  total: 2,
}

const network: components["schemas"]["NetworkDetail"] = {
  path: NETWORK_ID,
  name: "Grid",
  state: "ready",
  origin: "workflow",
  effective_role: "editor",
  components_count: { Generator: 2 },
}

const emptyTable = {
  component: "Carrier",
  limit: 50,
  offset: 0,
  attributes: {},
  columns: [],
  index: [],
  data: [],
  dtypes: {},
  total: 0,
}

let http: FetchStub

const entryOf = () => {
  const slice = useTabStore.getState().projects.p1
  return slice?.groups[0].entries.find((e) => e.key === KEY)
}

function Harness() {
  const entry = useTabStore((s) => s.projects.p1?.groups[0].entries.find((e) => e.key === KEY))
  if (!entry) return null
  return (
    <TabProvider groupId="g1" entry={entry} isFocused>
      <TablesView projectId="p1" path={NETWORK_ID} />
    </TabProvider>
  )
}

const setup = (
  fields: TabEntry["state"]["fields"] = {},
  scratch: TabEntry["state"]["scratch"] = {},
) => {
  const entry: TabEntry = {
    key: KEY,
    desc: { kind: "network", path: NETWORK_ID, projectId: "p1" },
    state: { fields, scratch },
  }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: { groups: [{ id: "g1", entries: [entry], activeKey: KEY }], focusedGroupId: "g1" },
    },
  })

  renderApp(<Harness />, { stub: http })
}

/** The <tr> for a row, which is what carries the keyboard affordance. */
const rowFor = (name: string) => screen.getByText(name).closest("tr") as HTMLElement

beforeEach(() => {
  http = stubFetch()
  useTabStore.setState({ projects: {}, activeProjectId: null })
  http.route(`/api/v1/projects/p1/networks`, { data: [] })
  http.route(`/api/v1/projects/p1/networks/detail`, network)
  http.route(`/api/v1/projects/p1/networks/components/Carrier`, emptyTable)
  http.route(`/api/v1/projects/p1/networks/components/Generator`, generatorTable)
})

describe("TablesView", () => {
  it("shows the network's rename note above the table", async () => {
    const note =
      "3 clashing names were suffixed with their component type: Link 1, Load 1, Store 1."
    http.route(`/api/v1/projects/p1/networks/detail`, { ...network, rename_note: note })
    setup()

    expect(await screen.findByRole("alert")).toHaveTextContent(note)
  })

  it("shows no note for a network nothing was renamed in", async () => {
    setup()
    await screen.findByText("gen1")

    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })

  it("lists each component under its served class name and count, in served order", async () => {
    http.route(`/api/v1/projects/p1/networks/detail`, {
      ...network,
      components_count: { StorageUnit: 3, Generator: 2 },
    })
    http.route(`/api/v1/projects/p1/networks/components/StorageUnit`, {
      ...emptyTable,
      component: "StorageUnit",
    })
    setup()

    const trigger = await screen.findByRole("combobox")
    await waitFor(() => expect(trigger).toHaveTextContent("StorageUnit (3)"))

    await userEvent.click(trigger)
    const options = await screen.findAllByRole("option")
    expect(options.map((o) => o.textContent)).toEqual(["StorageUnit (3)", "Generator (2)"])
  })

  it("renders a header per visible column and a row per index", async () => {
    setup()
    expect(await screen.findByText("gen1")).toBeInTheDocument()

    expect(screen.getByRole("columnheader", { name: "name" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "bus" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "carrier" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "p_nom" })).toBeInTheDocument()

    expect(screen.getByText("gen2")).toBeInTheDocument()
    expect(screen.getByText("bus1")).toBeInTheDocument()
    expect(screen.getByText("bus2")).toBeInTheDocument()
  })

  it("Enter on a focused row writes component and row into the tab state", async () => {
    setup()
    await screen.findByText("gen1")

    const row = rowFor("gen1")
    row.focus()
    expect(row).toHaveFocus()
    await userEvent.keyboard("{Enter}")

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen1")
    })
  })

  it("Space on a focused row selects it", async () => {
    setup()
    await screen.findByText("gen1")

    rowFor("gen1").focus()
    await userEvent.keyboard(" ")

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen1")
    })
  })

  it("click selects the row", async () => {
    setup()
    await screen.findByText("gen1")

    await userEvent.click(screen.getByText("gen2"))

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen2")
    })
  })

  it("seeds the search from the row field and keeps the scratch sort and hidden columns", async () => {
    setup(
      { component: "Generator", row: "bus7" },
      { tables: { Generator: { sortBy: "p_nom", hiddenCols: ["carrier"] } } },
    )
    await screen.findByText("gen1")

    expect(screen.getByPlaceholderText("Search…")).toHaveValue("bus7")
    expect(screen.queryByRole("columnheader", { name: "carrier" })).not.toBeInTheDocument()
    await waitFor(() => {
      const queries = http.requests
        .filter((r) => r.path.endsWith("/components/Generator"))
        .map((r) => r.url)
      expect(queries.at(-1)).toContain("search=bus7")
      expect(queries.at(-1)).toContain("sort_by=p_nom")
    })
    expect(entryOf()?.state.scratch).toEqual({
      tables: { Generator: { sortBy: "p_nom", hiddenCols: ["carrier"] } },
    })
  })

  it("keeps a typed search out of scratch and across a row click", async () => {
    setup({ component: "Generator" })
    await screen.findByText("gen1")

    await userEvent.type(screen.getByPlaceholderText("Search…"), "gen")
    await userEvent.click(screen.getByText("gen2"))

    await waitFor(() => expect(entryOf()?.state.fields.row).toBe("gen2"))
    expect(screen.getByPlaceholderText("Search…")).toHaveValue("gen")
    expect(entryOf()?.state.scratch).toEqual({})
  })

  it("a hidden column is omitted from header and cells", async () => {
    setup({}, { tables: { Generator: { hiddenCols: ["carrier"] } } })
    await screen.findByText("gen1")

    expect(screen.queryByRole("columnheader", { name: "carrier" })).not.toBeInTheDocument()
    expect(screen.queryByText("gas")).not.toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "bus" })).toBeInTheDocument()
  })

  describe("attribute metadata", () => {
    const withMeta = () =>
      http.route(`/api/v1/projects/p1/networks/components/Generator`, {
        ...generatorTable,
        description: "Power generator.",
        attributes: {
          p_nom: { unit: "MW", description: "Nominal power", default: 0 },
          bus: { unit: null, description: null, default: "" },
        },
      })

    it("shows a column's unit after its name", async () => {
      withMeta()
      setup()
      expect(await screen.findByText("MW")).toBeInTheDocument()
    })

    it("shows description, group and dtype, and default in the header tooltip", async () => {
      withMeta()
      setup()
      await userEvent.hover(await screen.findByRole("button", { name: /p_nom/ }))
      expect(await screen.findByText("Nominal power")).toBeInTheDocument()
      expect(screen.getByText(/· float64/)).toBeInTheDocument()
      expect(screen.getByText("Default: 0")).toBeInTheDocument()
    })

    it("keeps the single-line tooltip for a column without metadata", async () => {
      withMeta()
      setup()
      await userEvent.hover(await screen.findByRole("button", { name: /^bus/ }))
      expect(await screen.findByText(/· object/)).toBeInTheDocument()
      expect(screen.queryByText(/Default:/)).not.toBeInTheDocument()
    })

    it("captions the component with its description", async () => {
      withMeta()
      setup()
      expect(await screen.findByText("Power generator.")).toBeInTheDocument()
    })

    it("shows no caption without a description", async () => {
      setup()
      await screen.findByText("gen1")
      expect(screen.queryByText("Power generator.")).not.toBeInTheDocument()
    })
  })
})
