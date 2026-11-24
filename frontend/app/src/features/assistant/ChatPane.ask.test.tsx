/** ChatPane tests for ask cards. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import type { Question } from "@/lib/api/types"
import {
  answerMessage,
  askMessage,
  assistantMessage,
  http,
  installChatPaneLifecycle,
  isSend,
  MESSAGES_PATH,
  setup,
  streamingMessage,
  threeCardBatch,
  userMessage,
} from "./chat-pane.test.fixtures"
import { peekChatDraft, sessionDraftKey } from "./drafts"

installChatPaneLifecycle()

const prompt = userMessage("Study Europe")

describe("ChatPane ask cards", () => {
  it("renders a live batch enabled, with the eyebrow and the default pill", async () => {
    setup({ messages: [prompt, askMessage(threeCardBatch)] })
    expect(await screen.findByText("scope · 1 / 3")).toBeInTheDocument()
    expect(screen.getByText("default")).toBeInTheDocument()
    const europe = screen.getByRole("radio", { name: /Europe/ })
    expect(europe).toBeEnabled()
    expect(europe).toBeChecked()
    expect(screen.getByText("All EU countries")).toBeInTheDocument()
    expect(screen.getByRole("radio", { name: /Germany/ })).not.toBeChecked()
    expect(screen.getByLabelText("2030")).toBeEnabled()
    expect(screen.getByRole("button", { name: "Add storage" })).toBeEnabled()
  })

  it("shows just the key when position is null", async () => {
    const [choice] = threeCardBatch
    setup({
      messages: [prompt, askMessage([{ ...choice, position: null, total: null }])],
    })
    expect(await screen.findByText("scope")).toBeInTheDocument()
  })

  it("disables the cards of a drawn batch", async () => {
    setup({
      messages: [prompt, askMessage(threeCardBatch, { status: "streaming" })],
    })
    expect(await screen.findByRole("radio", { name: /Europe/ })).toBeDisabled()
    expect(screen.getByLabelText("2030")).toBeDisabled()
  })

  it("disables the cards of a batch on an older message", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        userMessage("Never mind", {
          id: "m4",
          created_at: "2026-08-17T09:31:00Z",
        }),
        assistantMessage({ id: "m5", created_at: "2026-08-17T09:32:00Z" }),
      ],
    })
    expect(await screen.findByRole("radio", { name: /Europe/ })).toBeDisabled()
  })

  it("disables every batch while another reply streams", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        userMessage("Hm", { id: "m4", created_at: "2026-08-17T09:31:00Z" }),
        { ...streamingMessage, id: "m5", created_at: "2026-08-17T09:32:00Z" },
      ],
    })
    expect(await screen.findByRole("radio", { name: /Europe/ })).toBeDisabled()
  })

  it("marks the answers of an answered batch and renders compact cards", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        answerMessage(
          [
            { question_id: "q1", key: "scope", values: ["de"] },
            {
              question_id: "q2",
              key: "horizons",
              values: ["y2030=100", "y2040=250"],
            },
            { question_id: "q3", key: "extras", values: [] },
          ],
          "Keep it small",
        ),
      ],
    })
    const germany = await screen.findByRole("radio", { name: /Germany/ })
    expect(germany).toBeDisabled()
    expect(germany).toBeChecked()
    const compact = screen.getByTestId("answer-cards")
    expect(within(compact).getByText("Germany")).toBeInTheDocument()
    expect(within(compact).getByText("100 MW")).toBeInTheDocument()
    expect(within(compact).getByText("250 MW")).toBeInTheDocument()
    expect(compact).toHaveTextContent("2030: 100 MW")
    expect(compact).toHaveTextContent("2040: 250 MW")
    expect(within(compact).getByText("answered in your own words below")).toBeInTheDocument()
    expect(screen.getByText("Keep it small")).toBeInTheDocument()
  })

  it("shows no bubble for an answer-only user message", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        answerMessage([{ question_id: "q1", key: "scope", values: ["eu"] }]),
      ],
    })
    await screen.findByTestId("answer-cards")
    const userRows = document.querySelectorAll("[data-from='user']")
    expect(userRows).toHaveLength(2)
    expect(userRows[1].querySelector("[data-slot='ai-message-content']")).toBeNull()
  })

  describe("picking and sending", () => {
    const [choice, number] = threeCardBatch
    const composerBox = () => screen.getByPlaceholderText(/in your own words/)
    const footerSend = () =>
      within(screen.getByText(/of \d picked/).parentElement!).getByRole("button", {
        name: "Send answers",
      })
    const start = (options: Parameters<typeof setup>[0]) => {
      setup(options)
      http.route(MESSAGES_PATH, { message_id: "m9" }, 200)
    }
    const sent = async (n = 1) => {
      await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(n))
      return http.requests.filter(isSend).map((r) => r.body)
    }

    it("sends a lone single choice on the click", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "",
        answers: [{ question_id: "q1", values: ["de"] }],
      })
    })

    it("sends a lone multiple choice on Continue, enabled once picked", async () => {
      const none = {
        ...choice,
        multiple: true,
        options: [
          { value: "eu", label: "Europe", detail: null, default: false },
          { value: "de", label: "Germany", detail: null, default: false },
        ],
      } as Question
      start({ messages: [prompt, askMessage([none])] })
      const cont = await screen.findByRole("button", { name: "Continue" })
      expect(cont).toBeDisabled()
      await userEvent.click(screen.getByRole("checkbox", { name: /Europe/ }))
      await userEvent.click(screen.getByRole("checkbox", { name: /Germany/ }))
      await userEvent.click(cont)
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [{ question_id: "q1", values: ["eu", "de"] }],
      })
    })

    it("sends a lone number on Continue", async () => {
      start({
        messages: [prompt, askMessage([{ ...number, position: null, total: null }])],
      })
      const cont = await screen.findByRole("button", { name: "Continue" })
      expect(cont).toBeDisabled()
      await userEvent.type(screen.getByLabelText("2030"), "100")
      await userEvent.type(screen.getByLabelText("2040"), "250")
      await userEvent.click(cont)
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [{ question_id: "q2", values: ["y2030=100", "y2040=250"] }],
      })
    })

    it("enables Send at once when every default is seeded, and sends once with all picks", async () => {
      const [c, n, t] = threeCardBatch
      const seeded: Question[] = [
        c,
        {
          ...(n as Extract<Question, { kind: "number" }>),
          fields: [
            { name: "y2030", label: "2030", default: 100 },
            { name: "y2040", label: "2040", default: 250 },
          ],
        },
        t,
      ]
      start({ messages: [prompt, askMessage(seeded)] })
      expect(await screen.findByText("2 of 3 picked")).toBeInTheDocument()
      const send = footerSend()
      expect(send).toBeDisabled()
      await userEvent.type(composerBox(), "Keep it small")
      expect(send).toBeEnabled()
      await userEvent.click(send)
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "Keep it small",
        answers: [
          { question_id: "q1", values: ["eu"] },
          { question_id: "q2", values: ["y2030=100", "y2040=250"] },
        ],
      })
      await waitFor(() => expect(composerBox()).toHaveValue(""))
    })

    it("enables the footer Send once every question is picked", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch.slice(0, 2))] })
      await screen.findByText(/of \d picked/)
      const send = footerSend()
      expect(screen.getByText("1 of 2 picked")).toBeInTheDocument()
      await userEvent.type(screen.getByLabelText("2030"), "100")
      await userEvent.type(screen.getByLabelText("2040"), "250")
      expect(screen.getByText("2 of 2 picked")).toBeInTheDocument()
      await userEvent.click(send)
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "",
        answers: [
          { question_id: "q1", values: ["eu"] },
          { question_id: "q2", values: ["y2030=100", "y2040=250"] },
        ],
      })
    })

    it("replaces an earlier pick when the user picks again", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      expect(screen.getByRole("radio", { name: /Europe/ })).not.toBeChecked()
      await userEvent.click(screen.getByRole("radio", { name: /Europe/ }))
      await userEvent.type(composerBox(), "ok{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "ok",
        answers: [{ question_id: "q1", values: ["eu"] }],
      })
    })

    it("sends typed content alone when no pick was touched", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await screen.findByText("scope · 1 / 3")
      await userEvent.type(composerBox(), "hello{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({ content: "hello" })
      expect(body).not.toHaveProperty("answers")
    })

    it("sends the touched pick with the typed content", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      await userEvent.type(composerBox(), "hello{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "hello",
        answers: [{ question_id: "q1", values: ["de"] }],
      })
    })

    it("fills and focuses the composer from a reading", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await userEvent.click(await screen.findByRole("button", { name: "Add storage" }))
      const box = composerBox()
      expect(box).toHaveValue("Add storage")
      expect(box).toHaveFocus()
    })

    it("sends a lone click without the composer draft", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      await userEvent.type(await screen.findByPlaceholderText(/in your own words/), "half typed")
      await userEvent.click(screen.getByRole("radio", { name: /Germany/ }))
      const [body] = await sent()
      expect(body).toMatchObject({ content: "" })
      expect(screen.getByPlaceholderText(/in your own words/)).toHaveValue("half typed")
      expect(peekChatDraft(sessionDraftKey("s1"))).toBe("half typed")
    })

    it("posts once on a double click while the send is pending", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      const germany = await screen.findByRole("radio", { name: /Germany/ })
      await userEvent.dblClick(germany)
      await sent()
      expect(http.requests.filter(isSend)).toHaveLength(1)
    })

    it("ignores clicks on stale cards", async () => {
      start({
        messages: [
          prompt,
          askMessage(threeCardBatch),
          userMessage("Hm", { id: "m4", created_at: "2026-08-17T09:31:00Z" }),
          assistantMessage({ id: "m5", created_at: "2026-08-17T09:32:00Z" }),
        ],
      })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      expect(screen.getByRole("radio", { name: /Germany/ })).not.toBeChecked()
      expect(http.requests.filter(isSend)).toHaveLength(0)
    })

    it("ignores clicks on a drawn card", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch, { status: "streaming" })] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      expect(screen.getByRole("radio", { name: /Germany/ })).not.toBeChecked()
      expect(http.requests.filter(isSend)).toHaveLength(0)
    })

    it("words the placeholder by card count", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      expect(await screen.findByPlaceholderText("Your answer, in your own words…")).toBeVisible()
    })

    it("words the placeholder for a batch", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      expect(
        await screen.findByPlaceholderText("Your answers, or the rest in your own words…"),
      ).toBeVisible()
    })
  })
})
