/** ChatPane tests: ChatPane.skills.test.tsx. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { http, isSend, settled, setup, installChatPaneLifecycle } from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane skills", () => {
  const sendBodies = () => http.requests.filter(isSend).map((r) => r.body)

  it("opens a menu on a lone slash, and a pick arms the skill and strips the token", async () => {
    setup()
    const box = await screen.findByPlaceholderText(/ask/i)
    await userEvent.type(box, "/st")
    expect(await screen.findByRole("option", { name: /Study/ })).toBeTruthy()

    await userEvent.keyboard("{Enter}")
    expect(box).toHaveValue("")
    expect(screen.queryByRole("listbox")).toBeNull()
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("picks from the menu with a click", async () => {
    setup()
    const box = await screen.findByPlaceholderText(/ask/i)
    await userEvent.type(box, "/")
    await userEvent.click(await screen.findByRole("option", { name: /Study/ }))
    expect(box).toHaveValue("")
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("opens no menu for an unknown token, and sends it as plain text", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "/foo")
    expect(screen.queryByRole("listbox")).toBeNull()
    http.reply({ message_id: "m9" })
    await userEvent.keyboard("{Enter}")
    await waitFor(() =>
      expect(sendBodies()).toEqual([
        { content: "/foo", skill: null, context: { focused: null, open: [] } },
      ]),
    )
  })

  it("sends the armed skill with the text", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.type(box, "Model Germany")
    http.reply({ message_id: "m9" })
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(sendBodies()).toEqual([
        { content: "Model Germany", skill: "study", context: { focused: null, open: [] } },
      ]),
    )
  })

  it("parses a typed /study command on submit without a pick", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "/study Model Germany")
    http.reply({ message_id: "m9" })
    await userEvent.keyboard("{Enter}")
    await waitFor(() =>
      expect(sendBodies()).toEqual([
        { content: "Model Germany", skill: "study", context: { focused: null, open: [] } },
      ]),
    )
  })

  it("allows an empty send only while a skill is armed", async () => {
    setup()
    await settled()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    const sendButton = screen.getByRole("button", { name: "Send" })
    expect(sendButton).toBeEnabled()
    http.reply({ message_id: "m9" })
    await userEvent.click(sendButton)
    await waitFor(() =>
      expect(sendBodies()).toEqual([
        { content: "", skill: "study", context: { focused: null, open: [] } },
      ]),
    )
  })

  it("keeps the skill armed when the send fails", async () => {
    setup()
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.click(screen.getByRole("button", { name: "Study" }))
    await userEvent.type(box, "Model Germany")
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(1))
    await waitFor(() => expect(box).toBeEnabled())
    expect(box).toHaveValue("Model Germany")
    expect(screen.getByRole("button", { name: "Study" })).toHaveAttribute("aria-pressed", "true")
  })

  it("shows the chip on and disabled once the session has the skill loaded", async () => {
    setup({ view: { skills: ["study"] } })
    http.route("/api/v1/agent/sessions/s1/study", { study: null })
    const chip = await screen.findByRole("button", { name: "Study on" })
    await waitFor(() => expect(chip).toBeDisabled())
    expect(chip).toHaveAttribute("aria-pressed", "true")
  })
})
