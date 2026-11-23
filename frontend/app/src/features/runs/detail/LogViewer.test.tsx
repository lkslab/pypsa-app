/**
 * LogViewer: the truncation notice, row identity across buffer drops and the
 * status strip, driven through a scripted EventSource. The rest of the viewer
 * (toolbar, filter, autoscroll) is exercised indirectly through RunPage.
 */
import { act, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { TabProvider } from "@/workspace"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { LogViewer } from "./LogViewer"

beforeEach(() => {
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
})

const tab = (runId: string, cancelling = false) => (
  <TabProvider
    groupId="g1"
    entry={{
      key: `run:${runId}`,
      desc: { kind: "run", runId, projectId: "p1" },
      state: { fields: {}, scratch: {} },
    }}
    isFocused
  >
    <LogViewer runId={runId} cancelling={cancelling} />
  </TabProvider>
)

const source = () => ScriptedEventSource.instances.at(-1)!

/** Wait for the source's microtask open, then push frames and let the 250 ms flush land. */
async function stream(frames: string[], opts: { done?: boolean } = {}) {
  await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
  await act(async () => {
    await Promise.resolve()
    for (const f of frames) source().emitRaw("message", f)
    if (opts.done) source().emitRaw("done", "")
  })
}

const lastLine = (text: string) => screen.findByText(text)

// A loaded CI runner took over 5 s to render a full 5000-line buffer in jsdom.
const FULL_BUFFER = { timeout: 30_000 }
const FULL_BUFFER_FIND = { timeout: 10_000 }

describe("LogViewer row identity across ring-buffer drops", () => {
  it(
    "keeps a surviving line in its own node when the buffer drops its head",
    FULL_BUFFER,
    async () => {
      render(tab("r1"))
      // A full 5000-line buffer, then one more line: alpha drops, bravo survives.
      await stream([
        ["alpha", "bravo", ...Array.from({ length: 4998 }, (_, i) => `fill${i}`)].join("\n"),
      ])
      const bravoNode = await screen.findByText("bravo", {}, FULL_BUFFER_FIND)

      await act(async () => source().emitRaw("message", "foxtrot"))
      expect(await screen.findByText("foxtrot", {}, FULL_BUFFER_FIND)).toBeInTheDocument()
      expect(screen.queryByText("alpha")).not.toBeInTheDocument()
      expect(screen.getByText("bravo")).toBe(bravoNode)
    },
  )
})

describe("LogViewer truncation notice", () => {
  it("shows the notice when lines were dropped", FULL_BUFFER, async () => {
    render(tab("r1"))
    await stream([Array.from({ length: 5120 }, (_, i) => `l${i}`).join("\n")])
    expect(
      await screen.findByText(/120 earlier lines dropped from this view/, {}, FULL_BUFFER_FIND),
    ).toBeInTheDocument()
  })

  it("shows no notice when nothing was dropped", async () => {
    render(tab("r1"))
    await stream(["a"])
    await lastLine("a")
    expect(screen.queryByText(/dropped/)).not.toBeInTheDocument()
  })
})

describe("LogViewer status strip", () => {
  it("reads streaming for a live stream", async () => {
    render(tab("r1"))
    await stream(["a\nb"])
    expect(await screen.findByText("streaming · 2 lines")).toBeInTheDocument()
  })

  it("reads cancelling while the stream is open and a cancel is pending", async () => {
    render(tab("r1", true))
    await stream(["a\nb"])
    expect(await screen.findByText("cancelling · 2 lines")).toBeInTheDocument()
  })

  it("keeps the ended label once the stream is done", async () => {
    render(tab("r1", true))
    await stream(["a"], { done: true })
    expect(await screen.findByText("stream ended · 1 lines")).toBeInTheDocument()
  })
})
