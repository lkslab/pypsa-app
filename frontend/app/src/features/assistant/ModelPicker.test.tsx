/**
 * The presentational model picker: a label for one configured model, a
 * Popover + Command combobox for several. It never maps the default to null
 * itself, so the choice reaches the caller as the raw model string.
 */
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/stores/dialogs"
import { ModelPicker } from "./ModelPicker"

let agentModels: string[] = []
let canConfigureModels = false
let deploymentMode: "local" | "server" = "server"

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ agentModels, canConfigureModels, deploymentMode }),
}))

const renderPicker = (props: Partial<React.ComponentProps<typeof ModelPicker>> = {}) =>
  render(
    <MemoryRouter>
      <ModelPicker value="model-a" onChange={vi.fn()} {...props} />
    </MemoryRouter>,
  )

afterEach(() => {
  useDialogStore.setState({ open: null })
  agentModels = []
  canConfigureModels = false
  deploymentMode = "server"
})

describe("ModelPicker", () => {
  it("renders nothing without a value", () => {
    agentModels = ["only-model"]
    const { container } = renderPicker({ value: null })
    expect(container).toBeEmptyDOMElement()
  })

  it("shows a single configured model as a plain label, no button", () => {
    agentModels = ["only-model"]
    renderPicker({ value: "only-model" })

    expect(screen.getByText("only-model")).toBeTruthy()
    expect(screen.queryByRole("button")).toBeNull()
  })

  it("shows the short name on the trigger with the full id in title", () => {
    agentModels = ["accounts/fireworks/models/glm-5p2", "accounts/fireworks/models/other"]
    renderPicker({ value: "accounts/fireworks/models/glm-5p2" })

    const trigger = screen.getByRole("button")
    expect(trigger).toHaveTextContent("glm-5p2")
    expect(trigger).toHaveAttribute("title", "accounts/fireworks/models/glm-5p2")
  })

  it("hands the caller the raw model string when a row is picked", async () => {
    agentModels = ["model-a", "model-b"]
    const onChange = vi.fn()
    renderPicker({ value: "model-a", onChange })

    await userEvent.click(screen.getByRole("button"))
    await userEvent.click(await screen.findByRole("option", { name: /model-b/ }))

    expect(onChange).toHaveBeenCalledWith("model-b")
  })

  it("clears the search query on a pick, not just on a manual close", async () => {
    agentModels = ["model-a", "model-b", "other-c"]
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    await userEvent.type(screen.getByPlaceholderText("Search models…"), "other")
    await userEvent.click(await screen.findByRole("option", { name: /other-c/ }))

    await userEvent.click(screen.getByRole("button"))
    expect(await screen.findByRole("option", { name: /model-b/ })).toBeInTheDocument()
  })

  it("narrows the rows as the user types", async () => {
    agentModels = ["model-a", "model-b", "other-c"]
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    expect(await screen.findByRole("option", { name: /model-b/ })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: /other-c/ })).toBeInTheDocument()

    await userEvent.type(screen.getByPlaceholderText("Search models…"), "other")

    expect(screen.getByRole("option", { name: /other-c/ })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /model-b/ })).not.toBeInTheDocument()
  })

  it("badges the default (first) model in the list", async () => {
    agentModels = ["model-a", "model-b"]
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    const defaultRow = await screen.findByRole("option", { name: /model-a/ })
    expect(within(defaultRow).getByText("default")).toBeInTheDocument()
    const otherRow = screen.getByRole("option", { name: /model-b/ })
    expect(within(otherRow).queryByText("default")).toBeNull()
  })

  it("marks the current pick with a check", async () => {
    agentModels = ["model-a", "model-b"]
    renderPicker({ value: "model-b" })

    await userEvent.click(screen.getByRole("button"))
    const currentRow = await screen.findByRole("option", { name: /model-b/ })
    expect(within(currentRow).getByLabelText("Current model")).toBeInTheDocument()
    const otherRow = screen.getByRole("option", { name: /model-a/ })
    expect(within(otherRow).queryByLabelText("Current model")).toBeNull()
  })

  it("shows the Manage models… footer for an admin, linking to Admin > Models", async () => {
    agentModels = ["model-a", "model-b"]
    canConfigureModels = true
    deploymentMode = "server"
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    const link = await screen.findByRole("link", { name: "Manage models…" })
    expect(link).toHaveAttribute("href", "/admin/models")
  })

  it("shows the footer in local mode since the local user is the admin", async () => {
    agentModels = ["model-a", "model-b"]
    canConfigureModels = true
    deploymentMode = "local"
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    expect(screen.queryByRole("link", { name: "Manage models…" })).toBeNull()
    await userEvent.click(await screen.findByRole("button", { name: "Manage models…" }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "assistant-model" })
  })

  it("hides the footer for a non-admin on a server", async () => {
    agentModels = ["model-a", "model-b"]
    canConfigureModels = false
    deploymentMode = "server"
    renderPicker({ value: "model-a" })

    await userEvent.click(screen.getByRole("button"))
    await screen.findByRole("option", { name: /model-b/ })
    expect(screen.queryByRole("link", { name: "Manage models…" })).not.toBeInTheDocument()
  })
})
