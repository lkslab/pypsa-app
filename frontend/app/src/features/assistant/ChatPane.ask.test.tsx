/** ChatPane tests for ask cards. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import type { AnswerPart, Question } from "@/lib/api/types"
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
  it("renders one card with a header, flat rows and a footer", async () => {
    setup({ messages: [prompt, askMessage(threeCardBatch)] })
    expect(await screen.findByText("3 questions")).toBeInTheDocument()
    expect(screen.getByText("1 of 3 answered")).toBeInTheDocument()
    expect(screen.getByText("Leave what you do not know")).toBeInTheDocument()
    expect(screen.getAllByTestId("ask-cards")).toHaveLength(1)
    expect(screen.getByText("Recommended")).toBeInTheDocument()
    const europe = screen.getByRole("radio", { name: /Europe/ })
    expect(europe).toBeEnabled()
    expect(europe).toBeChecked()
    expect(screen.getByText("All EU countries")).toBeInTheDocument()
    expect(screen.getByRole("radio", { name: /Germany/ })).not.toBeChecked()
    expect(screen.getByLabelText("2030")).toBeEnabled()
    expect(screen.getByPlaceholderText("Other…")).toBeEnabled()
  })

  it("shows neither header nor footer for a lone question, and no key anywhere", async () => {
    setup({ messages: [prompt, askMessage([threeCardBatch[0]])] })
    await screen.findByText("Which scope?")
    expect(screen.queryByText(/questions?$/)).toBeNull()
    expect(screen.queryByText("Leave what you do not know")).toBeNull()
    expect(screen.queryByText(/^scope\b/)).toBeNull()
    expect(screen.queryByText(/1 \/ 3/)).toBeNull()
  })

  it("renders no key in a batch", async () => {
    setup({ messages: [prompt, askMessage(threeCardBatch)] })
    await screen.findByText("3 questions")
    for (const key of ["scope", "horizons", "extras"]) {
      expect(screen.queryByText(new RegExp(`^${key}\\b`))).toBeNull()
    }
  })

  it("shows a text question's readings as radios and a free row", async () => {
    setup({ messages: [prompt, askMessage(threeCardBatch)] })
    const group = await screen.findByRole("radiogroup", { name: "Anything else?" })
    expect(within(group).getByRole("radio", { name: "Keep it simple" })).toBeEnabled()
    expect(within(group).getByRole("radio", { name: "Add storage" })).toBeEnabled()
    expect(within(group).getByPlaceholderText("Your own answer…")).toBeEnabled()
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
            { question_id: "q1", key: "scope", values: ["de"], other: false },
            {
              question_id: "q2",
              key: "horizons",
              values: ["y2030=100", "y2040=250"],
              other: false,
            },
            { question_id: "q3", key: "extras", values: [], other: false },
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
    expect(within(compact).getByText("Which scope?")).toBeInTheDocument()
    expect(within(compact).getByText("Anything else?")).toBeInTheDocument()
    expect(within(compact).getByText("skipped")).toBeInTheDocument()
    expect(within(compact).queryByText("scope")).toBeNull()
    expect(within(compact).queryByText("horizons")).toBeNull()
    expect(screen.getByText("Keep it small")).toBeInTheDocument()
  })

  it("shows an Other answer as its text", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        answerMessage([
          { question_id: "q1", key: "scope", values: ["Nordics only"], other: true },
          { question_id: "q3", key: "extras", values: ["Add storage"], other: false },
        ]),
      ],
    })
    const compact = await screen.findByTestId("answer-cards")
    expect(within(compact).getByText("Nordics only")).toBeInTheDocument()
    expect(within(compact).getByText("Add storage")).toBeInTheDocument()
    expect(within(compact).queryByText("skipped")).toBeNull()
  })

  it("shows an unknown choice option value as it is", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        answerMessage([{ question_id: "q1", key: "scope", values: ["fr"], other: false }]),
      ],
    })
    const compact = await screen.findByTestId("answer-cards")
    expect(within(compact).getByText("fr")).toBeInTheDocument()
  })

  it("reads a legacy empty answer as answered by the message text", async () => {
    // Stored before `other` existed: an empty answer meant the text answered it.
    const legacy = { question_id: "q3", key: "extras", values: [] } as unknown as Omit<
      AnswerPart,
      "type"
    >
    setup({
      messages: [prompt, askMessage(threeCardBatch), answerMessage([legacy], "Keep it small")],
    })
    const compact = await screen.findByTestId("answer-cards")
    expect(within(compact).getByText("answered in your own words below")).toBeInTheDocument()
    expect(within(compact).queryByText("skipped")).toBeNull()
  })

  it("shows no bubble for an answer-only user message", async () => {
    setup({
      messages: [
        prompt,
        askMessage(threeCardBatch),
        answerMessage([{ question_id: "q1", key: "scope", values: ["eu"], other: false }]),
      ],
    })
    await screen.findByTestId("answer-cards")
    const userRows = document.querySelectorAll("[data-from='user']")
    expect(userRows).toHaveLength(2)
    expect(userRows[1].querySelector("[data-slot='ai-message-content']")).toBeNull()
  })

  describe("picking and sending", () => {
    const [choice, number, text] = threeCardBatch
    const composerBox = () => screen.getByPlaceholderText(/reply in your own words/)
    const footerSend = () => screen.getByRole("button", { name: "Send answers" })
    const start = (options: Parameters<typeof setup>[0]) => {
      setup(options)
      http.route(MESSAGES_PATH, { message_id: "m9" }, 200)
    }
    const sent = async (n = 1) => {
      await waitFor(() => expect(http.requests.filter(isSend)).toHaveLength(n))
      return http.requests.filter(isSend).map((r) => r.body)
    }
    const text2 = { ...text, id: "q4", key: "more", question: "And then?" } as Question

    it("counts typed text as answered and enables Send", async () => {
      start({ messages: [prompt, askMessage([text, text2])] })
      await screen.findByText("0 of 2 answered")
      expect(footerSend()).toBeDisabled()
      const [free] = screen.getAllByPlaceholderText("Your own answer…")
      await userEvent.type(free, "  ")
      expect(screen.getByText("0 of 2 answered")).toBeInTheDocument()
      await userEvent.type(free, "Only wind")
      expect(screen.getByText("1 of 2 answered")).toBeInTheDocument()
      expect(footerSend()).toBeEnabled()
    })

    it("posts two text answers with their own ids", async () => {
      start({ messages: [prompt, askMessage([text, text2])] })
      const [a, b] = await screen.findAllByPlaceholderText("Your own answer…")
      await userEvent.type(a, "Only wind")
      await userEvent.type(b, "By 2040")
      await userEvent.click(footerSend())
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "",
        answers: [
          { question_id: "q3", values: ["Only wind"] },
          { question_id: "q4", values: ["By 2040"] },
        ],
      })
    })

    it("posts a clicked reading verbatim", async () => {
      start({ messages: [prompt, askMessage([text, text2])] })
      const [reading] = await screen.findAllByRole("radio", { name: "Add storage" })
      await userEvent.click(reading)
      expect(reading).toBeChecked()
      await userEvent.click(footerSend())
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [
          { question_id: "q3", values: ["Add storage"] },
          { question_id: "q4", values: [] },
        ],
      })
    })

    it("posts the typed Other text for a choice", async () => {
      start({ messages: [prompt, askMessage([choice, text2])] })
      await userEvent.type(await screen.findByPlaceholderText("Other…"), "France")
      expect(screen.getByRole("radio", { name: /Europe/ })).not.toBeChecked()
      await userEvent.click(footerSend())
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [
          { question_id: "q1", values: ["France"] },
          { question_id: "q4", values: [] },
        ],
      })
    })

    it("posts the unpicked questions with empty values", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      await userEvent.click(footerSend())
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [
          { question_id: "q1", values: ["de"] },
          { question_id: "q2", values: [] },
          { question_id: "q3", values: [] },
        ],
      })
    })

    it("sends a lone text question on Enter, not on Shift+Enter", async () => {
      start({ messages: [prompt, askMessage([text])] })
      const free = await screen.findByPlaceholderText("Your own answer…")
      await userEvent.type(free, "Only wind{Shift>}{Enter}{/Shift}")
      expect(http.requests.filter(isSend)).toHaveLength(0)
      await userEvent.type(free, "{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "",
        answers: [{ question_id: "q3", values: ["Only wind"] }],
      })
    })

    it("sends a lone text question on Continue, enabled once picked", async () => {
      start({ messages: [prompt, askMessage([text])] })
      const cont = await screen.findByRole("button", { name: "Continue" })
      expect(cont).toBeDisabled()
      await userEvent.click(screen.getByRole("radio", { name: "Keep it simple" }))
      await userEvent.click(cont)
      const [body] = await sent()
      expect(body).toMatchObject({ answers: [{ question_id: "q3", values: ["Keep it simple"] }] })
    })

    it("sends a lone single choice on the click", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "",
        answers: [{ question_id: "q1", values: ["de"] }],
      })
    })

    it("shows Continue for a lone single choice once Other has text", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      const other = await screen.findByPlaceholderText("Other…")
      expect(screen.queryByRole("button", { name: "Continue" })).toBeNull()
      await userEvent.type(other, "France")
      await userEvent.click(screen.getByRole("button", { name: "Continue" }))
      const [body] = await sent()
      expect(body).toMatchObject({ answers: [{ question_id: "q1", values: ["France"] }] })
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
      await userEvent.type(screen.getByPlaceholderText("Other…"), "France")
      await userEvent.click(cont)
      const [body] = await sent()
      expect(body).toMatchObject({
        answers: [{ question_id: "q1", values: ["eu", "de", "France"] }],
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

    it("leaves the free number row empty when a preset is picked", async () => {
      start({
        messages: [
          prompt,
          askMessage([
            {
              ...number,
              position: null,
              total: null,
              kind: "number",
              fields: [],
              presets: [{ value: 100, tag: null }],
            },
          ]),
        ],
      })
      await userEvent.click(await screen.findByRole("radio", { name: /100/ }))
      expect(screen.getByRole("radiogroup", { name: "Which horizons?" })).toBeInTheDocument()
      expect(screen.getByRole("spinbutton")).toHaveValue(null)
    })

    it("sends the batch with the composer text", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await screen.findByText("1 of 3 answered")
      await userEvent.type(composerBox(), "Keep it small")
      await userEvent.click(footerSend())
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "Keep it small",
        answers: [
          { question_id: "q1", values: ["eu"] },
          { question_id: "q2", values: [] },
          { question_id: "q3", values: [] },
        ],
      })
      await waitFor(() => expect(composerBox()).toHaveValue(""))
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
      await screen.findByText("3 questions")
      await userEvent.type(composerBox(), "hello{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({ content: "hello" })
      expect(body).not.toHaveProperty("answers")
    })

    it("posts the touched picks with the composer reply", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      await userEvent.click(await screen.findByRole("radio", { name: /Germany/ }))
      await userEvent.type(composerBox(), "hello{Enter}")
      const [body] = await sent()
      expect(body).toMatchObject({
        content: "hello",
        answers: [{ question_id: "q1", values: ["de"] }],
      })
    })

    it("sends a lone click without the composer draft", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      await userEvent.type(
        await screen.findByPlaceholderText(/reply in your own words/),
        "half typed",
      )
      await userEvent.click(screen.getByRole("radio", { name: /Germany/ }))
      const [body] = await sent()
      expect(body).toMatchObject({ content: "" })
      expect(screen.getByPlaceholderText(/reply in your own words/)).toHaveValue("half typed")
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

    it("words the placeholder the same for a lone question and a batch", async () => {
      start({ messages: [prompt, askMessage([choice])] })
      expect(await screen.findByPlaceholderText("Or reply in your own words…")).toBeVisible()
    })

    it("words the placeholder for a batch", async () => {
      start({ messages: [prompt, askMessage(threeCardBatch)] })
      expect(await screen.findByPlaceholderText("Or reply in your own words…")).toBeVisible()
    })
  })
})
