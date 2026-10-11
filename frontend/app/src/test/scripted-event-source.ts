/**
 * A stand-in for the browser's EventSource, since jsdom ships none and a test
 * needs to drive named SSE events by hand. Replays a scripted turn on a
 * microtask once the hook under test has subscribed, the same shape
 * useAgentTurn's real transport delivers a replay in.
 */
export type ScriptedEvent = [type: string, data?: unknown]

export class ScriptedEventSource {
  static instances: ScriptedEventSource[] = []
  static script: ScriptedEvent[] = []
  url: string
  closed = false
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>()

  constructor(url: string) {
    this.url = url
    ScriptedEventSource.instances.push(this)
    queueMicrotask(() => {
      for (const [type, data] of ScriptedEventSource.script) this.emit(type, data)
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

  /** A no-op once closed, like a real source. */
  emit(type: string, data?: unknown) {
    if (this.closed) return
    const payload = data === undefined ? undefined : JSON.stringify(data)
    for (const fn of this.listeners.get(type) ?? [])
      fn({ data: payload } as MessageEvent)
  }
}
