/**
 * A stand-in for the browser's EventSource, since jsdom ships none and a test
 * needs to drive named SSE events by hand. Replays a scripted turn on a
 * microtask once the hook under test has subscribed, the same shape
 * useAgentTurn's real transport delivers a replay in.
 */
import type { WireEvent } from "@/lib/api/client"

export class ScriptedEventSource {
  static instances: ScriptedEventSource[] = []
  static script: WireEvent[] = []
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

  /** The SSE name comes from the event itself, as on the wire. A no-op once closed, like a real source. */
  emit(event: WireEvent) {
    this.emitRaw(event.event, JSON.stringify(event))
  }

  /** A raw frame, for the malformed-JSON cases. */
  emitRaw(type: string, text: string) {
    if (this.closed) return
    for (const fn of this.listeners.get(type) ?? []) fn({ data: text } as MessageEvent)
  }
}
