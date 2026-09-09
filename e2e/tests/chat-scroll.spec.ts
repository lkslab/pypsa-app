/**
 * Regression guard for issue #179: on a project page whose conversation is
 * taller than the viewport, the wheel scrolls the chat, never the document.
 * The workbench is a fixed-height shell whose panes scroll internally; when the
 * chat pane's root loses its height bound it grows to fit its messages, the
 * document becomes the scrollable thing, and wheeling the chat drags the
 * sidebar and header along.
 *
 * The stack has no LLM key, so a real conversation cannot exist. Only the
 * assistant data is stubbed at the network layer — the version capability
 * flipped to ready, one session with a viewport-busting message history —
 * everything else (auth, the project, the shell) is real.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

const SESSION_ID = randomUUID()

/** Long enough that twenty of them overflow any sane viewport several times. */
const PARAGRAPH =
  "The optimal dispatch keeps the northern wind fleet at full output through " +
  "the night hours while the pumped hydro in the south absorbs the surplus. " +
  "Transmission across the central corridor is the binding constraint, so any " +
  "additional capacity there displaces the gas peakers first. ".repeat(3)

interface StubMessage {
  id: string
  role: "user" | "assistant"
  parts: { version: 1; parts: { type: "text"; text: string }[] }
  status: "complete"
  created_at: string
  input_tokens: null
  output_tokens: null
  cache_read_tokens: null
  cache_write_tokens: null
}

const LAST_MESSAGE_MARKER = "final-stub-message-e2e-179"

function stubMessages(): StubMessage[] {
  return Array.from({ length: 20 }, (_, i) => ({
    id: randomUUID(),
    role: i % 2 === 0 ? ("user" as const) : ("assistant" as const),
    parts: {
      version: 1 as const,
      parts: [
        {
          type: "text" as const,
          text: i === 19 ? `${PARAGRAPH} ${LAST_MESSAGE_MARKER}` : PARAGRAPH,
        },
      ],
    },
    status: "complete" as const,
    created_at: new Date(Date.UTC(2026, 0, 1, 0, i)).toISOString(),
    input_tokens: null,
    output_tokens: null,
    cache_read_tokens: null,
    cache_write_tokens: null,
  }))
}

test("wheel over the chat scrolls the conversation, not the page", async ({ page, request }) => {
  // Unique name: the stack is shared and never reset between runs.
  const projectName = `e2e-chat-scroll-${randomUUID().slice(0, 8)}`
  const created = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(created.status(), await created.text()).toBe(201)
  const { id: projectId } = (await created.json()) as { id: string }

  const now = new Date().toISOString()
  const session = {
    id: SESSION_ID,
    name: "Scroll regression session",
    model: null,
    instructions: null,
    project_id: projectId,
    pending_run: null,
    created_at: now,
    updated_at: now,
  }

  // The capability gate: the panel only asks for sessions when the version
  // endpoint says the agent is ready. Real body, one field overridden.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, agent: "ready" } })
  })
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) =>
    route.fulfill({ json: [session] }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${SESSION_ID}/messages$`), (route) =>
    route.fulfill({ json: stubMessages() }),
  )

  await page.goto(`/projects/${projectId}`)
  await expect(page.getByText(LAST_MESSAGE_MARKER)).toBeVisible()

  // The shell is fixed-height: with every pane scrolling internally the
  // document has nothing to scroll (the +1 absorbs subpixel rounding).
  const heights = await page.evaluate(() => ({
    document: document.documentElement.scrollHeight,
    viewport: window.innerHeight,
  }))
  expect(heights.document).toBeLessThanOrEqual(heights.viewport + 1)

  // use-stick-to-bottom's inner scroll element, the one overflow surface the
  // conversation owns. It must be the thing holding the overflow.
  const scroller = page.locator('[data-slot="ai-conversation"] > div').first()
  const overflow = await scroller.evaluate((el) => el.scrollHeight - el.clientHeight)
  expect(overflow).toBeGreaterThan(0)

  // Stick-to-bottom lands the scroller at the end before the wheel comes in.
  await expect
    .poll(() => scroller.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop))
    .toBeLessThanOrEqual(1)

  const bottomTop = await scroller.evaluate((el) => el.scrollTop)
  const box = await scroller.boundingBox()
  if (!box) throw new Error("chat scroller has no layout box")
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)

  // Wheel up over the chat moves the conversation…
  await page.mouse.wheel(0, -300)
  await expect.poll(() => scroller.evaluate((el) => el.scrollTop)).toBeLessThan(bottomTop)

  // …and wheel down (past the conversation's own end) never reaches the page.
  await page.mouse.wheel(0, 600)
  await page.waitForTimeout(200)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
})
