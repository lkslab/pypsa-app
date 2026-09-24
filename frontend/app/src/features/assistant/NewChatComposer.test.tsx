/**
 * The no-session hero. It shows the Direction A layout (heading, composer,
 * study-type tiles, model label) with no sparkle, subline or footer, and it
 * creates the session on the first send, handing the id and the typed text back
 * to the parent, with the tile picked under the composer when one was.
 */
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { createAgentSession, showApiError } from "@/lib/api/queries"
import { NewChatComposer } from "./NewChatComposer"
import { STUDY_TYPES } from "./study-types"

let agentModels: string[] = ["model-a", "model-b"]

vi.mock("@/stores/auth", () => ({
  useAuth: () => ({ agentModels }),
}))

vi.mock("@/lib/api/queries", () => ({
  createAgentSession: vi.fn(),
  showApiError: vi.fn(),
}))

const created = vi.mocked(createAgentSession)
const errored = vi.mocked(showApiError)

const PROJECT = "p1"

const session = { id: "s9", name: "New session", model: null, project_id: PROJECT }

beforeEach(() => {
  agentModels = ["model-a", "model-b"]
  created.mockResolvedValue(session as never)
})

afterEach(() => vi.clearAllMocks())

describe("NewChatComposer", () => {
  it("renders the Direction A hero with no sparkle, subline or footer", () => {
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    expect(screen.getByRole("heading", { name: "Where would you like to start?" })).toBeTruthy()
    expect(screen.getByPlaceholderText(/ask/i)).toBeTruthy()
    for (const t of STUDY_TYPES) {
      expect(screen.getByRole("button", { name: t.label, pressed: false })).toBeTruthy()
    }

    expect(
      screen.queryByText("Ask about this project's networks, or have a report written."),
    ).toBeNull()
    expect(screen.queryByRole("link", { name: "Browse networks" })).toBeNull()
    expect(document.querySelector(".lucide-sparkles")).toBeNull()
  })

  it("shows the default model as a plain label when only one is configured", () => {
    agentModels = ["only-model"]
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    expect(screen.getByText("only-model")).toBeTruthy()
    expect(screen.queryByRole("combobox")).toBeNull()
  })

  it("creates a default-model session and hands back the id and text on send", async () => {
    const onStarted = vi.fn()
    render(<NewChatComposer projectId={PROJECT} onStarted={onStarted} />)

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, null, null))
    expect(onStarted).toHaveBeenCalledWith("s9", "First question")
  })

  it("passes a non-default model chosen before the first message", async () => {
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: "model-b" }))

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Hello")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, "model-b", null))
  })

  it("keeps the text and skips onStarted when the create fails", async () => {
    created.mockRejectedValueOnce(new Error("boom"))
    const onStarted = vi.fn()
    render(<NewChatComposer projectId={PROJECT} onStarted={onStarted} />)

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Kept text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(errored).toHaveBeenCalled())
    expect(onStarted).not.toHaveBeenCalled()
    expect(box).toHaveValue("Kept text")
  })

  it("selects a tile, shows its chip in the toolbar and sends it with the session", async () => {
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    await userEvent.click(screen.getByRole("button", { name: "Capacity expansion" }))

    expect(screen.getByRole("button", { name: "Capacity expansion", pressed: true })).toBeTruthy()
    const chip = document.querySelector('[data-slot="study-type-chip"]')
    expect(chip?.textContent).toContain("Capacity expansion")
    expect(screen.getByRole("button", { name: "Clear study type" })).toBeTruthy()
    // A tile alone starts nothing, the reader still writes the first message.
    expect(created).not.toHaveBeenCalled()

    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Plan the mix")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(created).toHaveBeenCalledWith(PROJECT, null, "capacity-expansion"))
  })

  it("clicking the selected tile again deselects it", async () => {
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    await userEvent.click(screen.getByRole("button", { name: "Storage dispatch" }))
    await userEvent.click(screen.getByRole("button", { name: "Storage dispatch" }))

    expect(screen.getByRole("button", { name: "Storage dispatch", pressed: false })).toBeTruthy()
    expect(document.querySelector('[data-slot="study-type-chip"]')).toBeNull()
  })

  it("the chip's clear button drops the selection without touching the text", async () => {
    render(<NewChatComposer projectId={PROJECT} onStarted={vi.fn()} />)

    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Keep me")
    await userEvent.click(screen.getByRole("button", { name: "Import own network" }))
    await userEvent.click(screen.getByRole("button", { name: "Clear study type" }))

    expect(document.querySelector('[data-slot="study-type-chip"]')).toBeNull()
    expect(screen.getByRole("button", { name: "Import own network", pressed: false })).toBeTruthy()
    expect(box).toHaveValue("Keep me")
  })
})
