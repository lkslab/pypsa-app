/**
 * Regression guard for issue #179. The workbench is a fixed-height shell whose
 * panes scroll internally, so a conversation taller than the viewport must
 * scroll inside the chat pane, never the document.
 *
 * The stack has no LLM key, so the assistant data is stubbed at the network layer
 * and the session stream stays real.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

const SESSION_ID = randomUUID()

/** Long enough that twenty of them overflow any sane viewport several times. */
const PARAGRAPH = (
  "The optimal dispatch keeps the northern wind fleet at full output through " +
  "the night hours while the pumped hydro in the south absorbs the surplus. " +
  "Transmission across the central corridor is the binding constraint, so any " +
  "additional capacity there displaces the gas peakers first. "
).repeat(3)

interface StubMessage {
  id: string
  role: "user" | "assistant"
  parts: { version: 1; parts: { type: "text"; text: string }[] }
  parts_seq: string
  active: true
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
    parts_seq: "0",
    active: true as const,
    status: "complete" as const,
    created_at: new Date(Date.UTC(2026, 0, 1, 0, i)).toISOString(),
    input_tokens: null,
    output_tokens: null,
    cache_read_tokens: null,
    cache_write_tokens: null,
  }))
}

test("wheel over the chat scrolls the conversation, not the page", async ({ page, request }) => {
  // The stack is shared and never reset between runs, so the name is unique.
  const projectName = `e2e-chat-scroll-${randomUUID().slice(0, 8)}`
  const created = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(created.status(), await created.text()).toBe(201)
  const { id: projectId } = (await created.json()) as { id: string }

  const now = new Date().toISOString()
  const session = {
    id: SESSION_ID,
    name: "Scroll regression session",
    model: null,
    project_id: projectId,
    created_at: now,
    updated_at: now,
  }

  // The panel only asks for sessions once the version endpoint says the agent
  // is ready.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, agent: "ready" } })
  })
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) =>
    route.fulfill({ json: [session] }),
  )
  // The view carries the messages; its stream is left to the real backend.
  await page.route(new RegExp(`/api/v1/agent/sessions/${SESSION_ID}$`), (route) =>
    route.fulfill({ json: { ...session, messages: stubMessages(), monitors: [], seq: "0-0" } }),
  )

  await page.goto(`/projects/${projectId}`)
  await expect(page.getByText(LAST_MESSAGE_MARKER)).toBeVisible()

  // A healthy shell leaves the document nothing to scroll. The +1 absorbs
  // subpixel rounding.
  const heights = await page.evaluate(() => ({
    document: document.documentElement.scrollHeight,
    viewport: window.innerHeight,
  }))
  expect(heights.document).toBeLessThanOrEqual(heights.viewport + 1)

  // use-stick-to-bottom's inner scroll element, the one overflow surface the
  // conversation owns.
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

  await page.mouse.wheel(0, -300)
  await expect.poll(() => scroller.evaluate((el) => el.scrollTop)).toBeLessThan(bottomTop)

  // Wheeling past the conversation's own end must not reach the page.
  await page.mouse.wheel(0, 600)
  await page.waitForTimeout(200)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
})
