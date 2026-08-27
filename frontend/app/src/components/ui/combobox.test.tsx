/**
 * The combobox is the single-select picker for unbounded option lists. What
 * matters is that typing narrows the list, choosing an option reports its value
 * and closes the popup, and a query that matches nothing shows the empty text.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { Combobox, type ComboboxOption } from "./combobox"

const OPTIONS: ComboboxOption[] = [
  { value: "1", label: "pypsa-eur", keywords: ["a1b2c3d4"] },
  { value: "2", label: "pypsa-de", keywords: ["e5f6a7b8"] },
  { value: "3", label: "sector-coupled", keywords: ["c9d0e1f2"] },
]

const setup = (props: Partial<Parameters<typeof Combobox>[0]> = {}) => {
  const onSelect = vi.fn()
  render(
    <Combobox
      options={OPTIONS}
      value={null}
      onSelect={onSelect}
      placeholder="Pick a run…"
      emptyText="No runs found."
      {...props}
    />,
  )
  return { onSelect }
}

const open = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByRole("combobox"))
  // The popup opens in a rAF, so wait for it rather than asserting synchronously.
  await screen.findByPlaceholderText("Search…")
}

describe("Combobox", () => {
  it("filters options as the user types", async () => {
    const user = userEvent.setup()
    setup()
    await open(user)
    expect(screen.getByRole("option", { name: /pypsa-eur/ })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: /sector-coupled/ })).toBeInTheDocument()

    await user.type(screen.getByPlaceholderText("Search…"), "sector")
    expect(screen.getByRole("option", { name: /sector-coupled/ })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /pypsa-eur/ })).not.toBeInTheDocument()
  })

  it("filters on keywords as well as the label", async () => {
    const user = userEvent.setup()
    setup()
    await open(user)
    await user.type(screen.getByPlaceholderText("Search…"), "e5f6a7b8")
    expect(screen.getByRole("option", { name: /pypsa-de/ })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /pypsa-eur/ })).not.toBeInTheDocument()
  })

  it("reports the chosen value and closes on select", async () => {
    const user = userEvent.setup()
    const { onSelect } = setup()
    await open(user)
    await user.click(screen.getByRole("option", { name: /pypsa-de/ }))
    expect(onSelect).toHaveBeenCalledExactlyOnceWith("2")
    expect(screen.queryByRole("option")).not.toBeInTheDocument()
  })

  it("shows the empty text when nothing matches", async () => {
    const user = userEvent.setup()
    setup()
    await open(user)
    await user.type(screen.getByPlaceholderText("Search…"), "nonexistent")
    expect(screen.getByText("No runs found.")).toBeInTheDocument()
    expect(screen.queryByRole("option")).not.toBeInTheDocument()
  })

  it("shows the selected option's label on the trigger", () => {
    setup({ value: "3" })
    // A combobox role takes its name from a label, not content, so assert the text.
    expect(screen.getByRole("combobox")).toHaveTextContent("sector-coupled")
  })

  it("shows the placeholder when nothing is selected", () => {
    setup()
    expect(screen.getByRole("combobox")).toHaveTextContent("Pick a run…")
  })
})
