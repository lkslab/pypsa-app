/**
 * The toolbar every list surface shares. These are controlled components, so the
 * thing worth pinning is what they hand back to the caller — a renamed handler
 * here silently stops filtering or paging with nothing for tsc to catch.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { ColumnsMenu, FacetFilter, Pager, SearchInput, SortButton } from "./list-controls"

describe("SearchInput", () => {
  it("reports each keystroke to the caller", async () => {
    const onChange = vi.fn()
    render(<SearchInput value="" onChange={onChange} placeholder="Search" />)
    await userEvent.type(screen.getByPlaceholderText("Search"), "co")
    expect(onChange).toHaveBeenCalledTimes(2)
  })

  it("shows the value it is given", () => {
    render(<SearchInput value="coal" onChange={vi.fn()} placeholder="Search" />)
    expect(screen.getByPlaceholderText("Search")).toHaveValue("coal")
  })
})

describe("FacetFilter", () => {
  const options = [
    { value: "public", label: "Public" },
    { value: "private", label: "Private" },
  ]

  it("renders nothing when the facet has no options", () => {
    const { container } = render(
      <FacetFilter title="Visibility" options={[]} selected={[]} onChange={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it("adds a value on select", async () => {
    const onChange = vi.fn()
    render(<FacetFilter title="Visibility" options={options} selected={[]} onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: /visibility/i }))
    await userEvent.click(await screen.findByText("Public"))
    expect(onChange).toHaveBeenCalledWith(["public"])
  })

  it("removes a value that was already selected", async () => {
    const onChange = vi.fn()
    render(
      <FacetFilter
        title="Visibility"
        options={options}
        selected={["public"]}
        onChange={onChange}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: /visibility/i }))
    await userEvent.click(await screen.findByText("Public"))
    expect(onChange).toHaveBeenCalledWith([])
  })

  it("shows how many are selected, and clears them all", async () => {
    const onChange = vi.fn()
    render(
      <FacetFilter
        title="Visibility"
        options={options}
        selected={["public", "private"]}
        onChange={onChange}
      />,
    )
    expect(screen.getByText("2")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /visibility/i }))
    await userEvent.click(await screen.findByText("Clear filter"))
    expect(onChange).toHaveBeenCalledWith([])
  })
})

describe("ColumnsMenu", () => {
  const columns = [
    { value: "name", label: "Name" },
    { value: "size", label: "Size" },
  ]

  it("hides a visible column", async () => {
    const onChange = vi.fn()
    render(<ColumnsMenu columns={columns} hidden={[]} onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: /columns/i }))
    await userEvent.click(await screen.findByText("Size"))
    expect(onChange).toHaveBeenCalledWith(["size"])
  })

  it("brings a hidden column back", async () => {
    const onChange = vi.fn()
    render(<ColumnsMenu columns={columns} hidden={["size"]} onChange={onChange} />)
    await userEvent.click(screen.getByRole("button", { name: /columns/i }))
    await userEvent.click(await screen.findByText("Size"))
    expect(onChange).toHaveBeenCalledWith([])
  })

  it("renders a custom trigger label", () => {
    render(<ColumnsMenu columns={columns} hidden={[]} onChange={vi.fn()} label="Attributes" />)
    expect(screen.getByRole("button", { name: "Attributes" })).toBeInTheDocument()
  })
})

describe("SortButton", () => {
  it("asks for the field it labels", async () => {
    const onSort = vi.fn()
    render(
      <SortButton field="name" sortBy="created" sortDir="desc" onSort={onSort}>
        Name
      </SortButton>,
    )
    await userEvent.click(screen.getByRole("button", { name: /name/i }))
    expect(onSort).toHaveBeenCalledWith("name")
  })

  it("shows a direction arrow only on the column being sorted", () => {
    const { container, rerender } = render(
      <SortButton field="name" sortBy="created" sortDir="desc" onSort={vi.fn()}>
        Name
      </SortButton>,
    )
    expect(container.querySelector("svg")).toBeNull()

    rerender(
      <SortButton field="name" sortBy="name" sortDir="asc" onSort={vi.fn()}>
        Name
      </SortButton>,
    )
    expect(container.querySelector("svg")).not.toBeNull()
  })
})

describe("Pager", () => {
  const setup = (offset: number, total: number) => {
    const onOffset = vi.fn()
    render(<Pager offset={offset} pageSize={25} total={total} onOffset={onOffset} />)
    return {
      onOffset,
      prev: screen.getByRole("button", { name: "Previous page" }),
      next: screen.getByRole("button", { name: "Next page" }),
    }
  }

  it("counts pages from one", () => {
    setup(0, 60)
    expect(screen.getByText("1 / 3")).toBeInTheDocument()
  })

  it("shows one page for an empty result set rather than zero", () => {
    setup(0, 0)
    expect(screen.getByText("1 / 1")).toBeInTheDocument()
  })

  it("cannot go back from the first page", () => {
    expect(setup(0, 60).prev).toBeDisabled()
  })

  it("cannot go past the last page", () => {
    expect(setup(50, 60).next).toBeDisabled()
  })

  it("steps forward a page at a time", async () => {
    const { onOffset, next } = setup(25, 100)
    await userEvent.click(next)
    expect(onOffset).toHaveBeenCalledWith(50)
  })

  it("steps back a page at a time", async () => {
    const { onOffset, prev } = setup(25, 100)
    await userEvent.click(prev)
    expect(onOffset).toHaveBeenCalledWith(0)
  })
})
