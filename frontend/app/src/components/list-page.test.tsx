/**
 * ListShell and ListPage over a routed stub list: the request the URL produces
 * and what the table, toolbar and footer render from the answer.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { queryOptions } from "@tanstack/react-query"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import type { ListColumn } from "./list-controls"
import { ListPage, ListShell, type ListParams } from "./list-page"

interface Item {
  id: string
  name: string
  note: string
}

const COLUMNS: ListColumn<Item>[] = [
  { value: "note", label: "Note", sortField: "note", cell: (r) => r.note },
]

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const item = (n: number): Item => ({ id: `i${n}`, name: `item-${n}`, note: `note-${n}` })

function Probe() {
  const { search } = useLocation()
  return <div data-testid="search">{search}</div>
}

function routeItems(total: number, rows: Item[]) {
  // A function body opts out of the schema check, the rows are not projects.
  http.route("/api/v1/projects/", () => ({ data: rows, meta: { total } }))
}

type StubKey = (string | ListParams)[]

const stubQuery = (p: ListParams) =>
  queryOptions({
    queryKey: ["stub-list", p],
    queryFn: async () => {
      const q = new URLSearchParams(
        Object.entries(p).flatMap(([k, v]) => (v === undefined ? [] : [[k, String(v)]])),
      )
      const res = await fetch(`http://localhost/api/v1/projects/?${q}`)
      return (await res.json()) as { data: Item[]; meta: { total: number } }
    },
  })

const page = (
  props: Partial<
    Parameters<typeof ListPage<Item, { data: Item[]; meta: { total: number } }, "kind", StubKey>>[0]
  > = {},
) => (
  <>
    <ListPage<Item, { data: Item[]; meta: { total: number } }, "kind", StubKey>
      storageKey="stub"
      query={stubQuery}
      columns={COLUMNS}
      sort={{ by: "created_at" }}
      noun="item"
      searchPlaceholder="Search items…"
      primary={{ header: "Name", sortField: "name", cell: (r) => r.name }}
      rowKey={(r) => r.id}
      empty={{ title: "Nothing yet", description: "Add one", action: <button>Add item</button> }}
      filteredEmpty="No items match."
      {...props}
    />
    <Probe />
  </>
)

const lastQuery = () => {
  const reqs = apiRequests(http)
  return new URL(reqs[reqs.length - 1].url, "http://x").searchParams
}

describe("ListShell", () => {
  it("renders the title, description and actions", () => {
    renderApp(
      <ListShell title="Things" description="All of them" actions={<button>New</button>}>
        <div>body</div>
      </ListShell>,
    )
    expect(screen.getByRole("heading", { name: "Things" })).toBeInTheDocument()
    expect(screen.getByText("All of them")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "New" })).toBeInTheDocument()
  })
})

describe("ListPage", () => {
  it("sends the URL state as list params", async () => {
    routeItems(1, [item(1)])
    renderApp(page(), { stub: http, route: "/?offset=0&sort=name&dir=asc" })

    await screen.findByText("item-1")
    const q = lastQuery()
    expect(q.get("offset")).toBe("0")
    expect(q.get("limit")).toBe("25")
    expect(q.get("sort_by")).toBe("name")
    expect(q.get("sort_dir")).toBe("asc")
  })

  it("sends the search as filter_q and puts it in the URL", async () => {
    routeItems(1, [item(1)])
    renderApp(page(), { stub: http })
    await screen.findByText("item-1")

    await userEvent.type(screen.getByPlaceholderText("Search items…"), "zz")

    await waitFor(() => expect(lastQuery().get("filter_q")).toContain("zz"))
    expect(screen.getByTestId("search")).toHaveTextContent("q=zz")
  })

  it("pages through the footer", async () => {
    routeItems(
      30,
      Array.from({ length: 25 }, (_, i) => item(i)),
    )
    renderApp(page(), { stub: http })
    await screen.findByText("item-0")
    expect(screen.getByText("30 items")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: /next/i }))

    await waitFor(() => expect(lastQuery().get("offset")).toBe("25"))
  })

  it("resets a stale offset beyond the total", async () => {
    routeItems(3, [item(1)])
    renderApp(page(), { stub: http, route: "/?offset=50" })

    await waitFor(() => expect(screen.getByTestId("search")).toHaveTextContent(/^$/))
    await waitFor(() => expect(lastQuery().get("offset")).toBe("0"))
  })

  it("hides a column through the columns menu", async () => {
    routeItems(1, [item(1)])
    renderApp(page(), { stub: http })
    await screen.findByText("note-1")

    await userEvent.click(screen.getByRole("button", { name: /columns/i }))
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Note" }))

    await waitFor(() => expect(screen.queryByText("note-1")).not.toBeInTheDocument())
    expect(screen.getByText("item-1")).toBeInTheDocument()
  })

  it("renders the empty copy and action when there are no rows", async () => {
    routeItems(0, [])
    renderApp(page(), { stub: http })

    expect(await screen.findByText("Nothing yet")).toBeInTheDocument()
    expect(screen.getByText("Add one")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Add item" })).toBeInTheDocument()
  })

  it("renders the filtered-empty title and clears filters on the button", async () => {
    routeItems(0, [])
    renderApp(page(), { stub: http, route: "/?q=nope" })

    expect(await screen.findByText("No items match.")).toBeInTheDocument()
    expect(screen.queryByText("Nothing yet")).not.toBeInTheDocument()

    await userEvent.click(
      within(screen.getByRole("table")).getByRole("button", { name: "Clear filters" }),
    )

    await waitFor(() => expect(screen.getByTestId("search")).toHaveTextContent(/^$/))
    expect(await screen.findByText("Nothing yet")).toBeInTheDocument()
  })

  it("shows skeleton rows while pending", async () => {
    routeItems(1, [item(1)])
    const { container } = renderApp(page(), { stub: http })

    expect(container.querySelectorAll("tbody tr")).toHaveLength(5)
    await screen.findByText("item-1")
    expect(container.querySelectorAll("tbody tr")).toHaveLength(1)
  })

  it("resets the offset when the search changes", async () => {
    routeItems(
      30,
      Array.from({ length: 25 }, (_, i) => item(i)),
    )
    renderApp(page(), { stub: http, route: "/?offset=25" })
    await screen.findByText("item-0")

    await userEvent.type(screen.getByPlaceholderText("Search items…"), "z")

    await waitFor(() => expect(screen.getByTestId("search")).not.toHaveTextContent("offset"))
    expect(screen.getByTestId("search")).toHaveTextContent("q=z")
  })

  it("hides the search box without a placeholder", async () => {
    routeItems(1, [item(1)])
    renderApp(page({ searchPlaceholder: undefined }), { stub: http })
    await screen.findByText("item-1")
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  })

  it("uses the singular noun at exactly one result", async () => {
    routeItems(1, [item(1)])
    renderApp(page(), { stub: http })
    await screen.findByText("item-1")
    expect(screen.getByText("1 item")).toBeInTheDocument()
  })

  it("renders a facet and binds it to the URL and the filter", async () => {
    routeItems(1, [item(1)])
    renderApp(
      page({
        facets: [{ name: "kind", title: "Kind", options: [{ value: "a", label: "Alpha" }] }],
      }),
      { stub: http },
    )
    await screen.findByText("item-1")

    await userEvent.click(screen.getByRole("button", { name: /kind/i }))
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Alpha" }))

    await waitFor(() => expect(screen.getByTestId("search")).toHaveTextContent("kind=a"))
    await waitFor(() =>
      expect(JSON.parse(lastQuery().get("filter_q")!)).toEqual({
        type: "in",
        field: "kind",
        values: ["a"],
      }),
    )
  })

  it("shows Reset when filtered and clears on click", async () => {
    routeItems(1, [item(1)])
    renderApp(page(), { stub: http, route: "/?q=x" })
    await screen.findByText("item-1")

    await userEvent.click(screen.getByRole("button", { name: "Reset" }))

    await waitFor(() => expect(screen.getByTestId("search")).toHaveTextContent(/^$/))
    expect(screen.queryByRole("button", { name: "Reset" })).not.toBeInTheDocument()
  })

  it("renders the toolbar slot", async () => {
    routeItems(1, [item(1)])
    renderApp(page({ toolbar: <button>Export</button> }), { stub: http })
    expect(await screen.findByRole("button", { name: "Export" })).toBeInTheDocument()
  })
})
