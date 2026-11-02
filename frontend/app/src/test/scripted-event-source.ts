/**
 * A stand-in for the browser's EventSource, since jsdom ships none and a test
 * needs to drive named SSE events by hand. Replays a scripted turn on a
 * microtask once the hook under test has subscribed, the same shape
 * useAgentTurn's real transport delivers a replay in.
 */
import type { AgentMessageResponse, TurnOutcome, WireFrame } from "@/lib/api/client"

export class ScriptedEventSource {
  static instances: ScriptedEventSource[] = []
  static script: WireFrame[] = []
  url: string
  closed = false
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>()

  constructor(url: string) {
    this.url = url
    ScriptedEventSource.instances.push(this)
    queueMicrotask(() => {
      for (const event of ScriptedEventSource.script) this.emit(event)
    })
  }

  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn])
  }

  removeEventListener(type: string, fn: (e: MessageEvent) => void) {
    this.listeners.set(
      type,
      (this.listeners.get(type) ?? []).filter((l) => l !== fn),
    )
  }

  close() {
    this.closed = true
  }

  /** The SSE name comes from the event itself, as on the wire, and a closed source ignores it. */
  emit(event: WireFrame) {
    this.emitRaw(event.event, JSON.stringify(event))
  }

  /** A raw frame, for the malformed-JSON cases. */
  emitRaw(type: string, text: string) {
    if (this.closed) return
    for (const fn of this.listeners.get(type) ?? []) fn({ data: text } as MessageEvent)
  }
}

/** The `message` frame that ends a turn: the settled row, with the failure and tokens it carries. */
export function settledFrame(
  id: string,
  status: TurnOutcome,
  extra: Partial<AgentMessageResponse> = {},
): WireFrame {
  return {
    event: "message",
    message: {
      id,
      role: "assistant",
      parts: { version: 1, parts: [] },
      parts_seq: "0",
      active: true,
      status,
      created_at: "2026-08-17T09:30:00Z",
      ...extra,
    },
  }
}
