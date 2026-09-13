/**
 * The presentational model picker: a label for one configured model, a select
 * for several. It never maps the default to null itself, so the choice reaches
 * the caller as the raw model string.
 */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { ModelPicker } from "./ModelPicker"

let agentModels: string[] = []

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ agentModels }),
}))

afterEach(() => {
  agentModels = []
})

describe("ModelPicker", () => {
  it("renders nothing without a value", () => {
    agentModels = ["only-model"]
    const { container } = render(<ModelPicker value={null} onChange={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it("shows a single configured model as a plain label, no combobox", () => {
    agentModels = ["only-model"]
    render(<ModelPicker value="only-model" onChange={vi.fn()} />)

    expect(screen.getByText("only-model")).toBeTruthy()
    expect(screen.queryByRole("combobox")).toBeNull()
  })

  it("hands the caller the raw model string when one of several is picked", async () => {
    agentModels = ["model-a", "model-b"]
    const onChange = vi.fn()
    render(<ModelPicker value="model-a" onChange={onChange} />)

    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: "model-b" }))

    expect(onChange).toHaveBeenCalledWith("model-b")
  })
})
