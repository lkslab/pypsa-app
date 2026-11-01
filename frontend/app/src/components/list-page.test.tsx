/**
 * The two-layer scaffold every list surface shares. `ListBody` owns the
 * toolbar-table-footer wiring; the thing worth pinning is what it hands back
 * on a search change and what it renders for the slots and the footer math.
 * `ListShell` is the page chrome around it.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { ListState } from "@/components/use-list-state"
import { ListBody, ListShell } from "./list-page"

const baseList: ListState<"owner"> = {
  search: "",
  offset: 0,
  sortBy: "created_at",
  sortDir: "desc",
  hiddenCols: [],
  owner: [],
}

// Spreading a generic intersection type loses field-level typing, so an
// explicit helper keeps the override typed instead of widening to `never`.
const withOffset = (offset: number): ListState<"owner"> => ({ ...baseList, offset })

describe("ListBody", () => {
  it("resets the offset to 0 when the search changes", async () => {
    const setList = vi.fn()
    render(
      <ListBody
        list={withOffset(25)}
        setList={setList}
        filtered={false}
        clearFilters={vi.fn()}
        total={0}
        noun="network"
        searchPlaceholder="Search networks…"
      >
        <div />
      </ListBody>,
    )
    await userEvent.type(screen.getByPlaceholderText("Search networks…"), "x")
    expect(setList).toHaveBeenCalledWith({ search: "x", offset: 0 })
  })

  it("renders the facets and trailing slots", () => {
    render(
      <ListBody
        list={baseList}
        setList={vi.fn()}
        filtered={false}
        clearFilters={vi.fn()}
        total={0}
        noun="network"
        searchPlaceholder="Search"
        facets={<button>Owner facet</button>}
        trailing={<button>Trailing action</button>}
      >
        <div />
      </ListBody>,
    )
    expect(screen.getByRole("button", { name: "Owner facet" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Trailing action" })).toBeInTheDocument()
  })

  it("renders the children it is given as the table", () => {
    render(
      <ListBody
        list={baseList}
        setList={vi.fn()}
        filtered={false}
        clearFilters={vi.fn()}
        total={0}
        noun="network"
        searchPlaceholder="Search"
      >
        <div data-testid="table-slot">the table</div>
      </ListBody>,
    )
    expect(screen.getByTestId("table-slot")).toBeInTheDocument()
  })

  it("shows the total pluralized, and does pager math at page size 25", () => {
    render(
      <ListBody
        list={withOffset(25)}
        setList={vi.fn()}
        filtered={false}
        clearFilters={vi.fn()}
        total={60}
        noun="network"
        searchPlaceholder="Search"
      >
        <div />
      </ListBody>,
    )
    expect(screen.getByText("60 networks")).toBeInTheDocument()
    // offset 25 / pageSize 25 -> page 2; ceil(60/25) -> 3 pages
    expect(screen.getByText("2 / 3")).toBeInTheDocument()
  })

  it("hides the search box when no placeholder is given", () => {
    render(
      <ListBody list={baseList} setList={vi.fn()} filtered={false} clearFilters={vi.fn()} total={0} noun="row">
        <div />
      </ListBody>,
    )
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  })

  it("keeps the noun singular for exactly one result", () => {
    render(
      <ListBody
        list={baseList}
        setList={vi.fn()}
        filtered={false}
        clearFilters={vi.fn()}
        total={1}
        noun="network"
        searchPlaceholder="Search"
      >
        <div />
      </ListBody>,
    )
    expect(screen.getByText("1 network")).toBeInTheDocument()
  })
})

describe("ListShell", () => {
  it("renders the title, description and actions", () => {
    render(
      <ListShell title="Networks" description="Browse networks." actions={<button>Import</button>}>
        <div>body</div>
      </ListShell>,
    )
    expect(screen.getByRole("heading", { name: "Networks" })).toBeInTheDocument()
    expect(screen.getByText("Browse networks.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Import" })).toBeInTheDocument()
    expect(screen.getByText("body")).toBeInTheDocument()
  })
})
