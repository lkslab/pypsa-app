/**
 * A stand-in for the browser's EventSource, since jsdom ships none and a test
 * needs to drive named SSE events by hand, including drops and fatal closes.
 */
import type { AgentMessageResponse, TurnOutcome, WireFrame } from "@/lib/api/types"

export class ScriptedEventSource {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 2
  static instances: ScriptedEventSource[] = []
  static script: WireFrame[] = []
  /** The next auto-assigned log id's millisecond field; ids read `"<nextId>-0"`. */
  static nextId = 1

  static reset() {
    ScriptedEventSource.instances = []
    ScriptedEventSource.script = []
    ScriptedEventSource.nextId = 1
  }

  url: string
  closed = false
  readyState = ScriptedEventSource.CONNECTING
  onopen: ((e: Event) => void) | null = null
  onerror: ((e: Event) => void) | null = null
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>()

  constructor(url: string, _init?: EventSourceInit) {
    this.url = url
    ScriptedEventSource.instances.push(this)
    queueMicrotask(() => {
      this.open()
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
    this.readyState = ScriptedEventSource.CLOSED
  }

  /** The transport connected (or reconnected); a closed source stays silent. */
  open() {
    if (this.closed) return
    this.readyState = ScriptedEventSource.OPEN
    this.onopen?.(new Event("open"))
  }

  /** A drop the browser retries itself: CONNECTING, then `onerror`. */
  drop() {
    this.readyState = ScriptedEventSource.CONNECTING
    this.onerror?.(new Event("error"))
  }

  /** A fatal close the browser gives up on: CLOSED, then `onerror`. */
  fail() {
    this.readyState = ScriptedEventSource.CLOSED
    this.onerror?.(new Event("error"))
  }

  /** The SSE name comes from the event itself, as on the wire; the log id is auto-assigned unless given. */
  emit(event: WireFrame, id = `${ScriptedEventSource.nextId++}-0`) {
    this.emitRaw(event.event, JSON.stringify(event), id)
  }

  /** A raw frame, for the malformed-JSON cases. A closed source ignores it. */
  emitRaw(type: string, text: string, id = `${ScriptedEventSource.nextId++}-0`) {
    if (this.closed) return
    for (const fn of this.listeners.get(type) ?? [])
      fn({ data: text, lastEventId: id } as MessageEvent)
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
