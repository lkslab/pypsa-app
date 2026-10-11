/**
 * A stand-in for the browser's EventSource, since jsdom ships none and a test
 * needs to drive named SSE events by hand. Replays a scripted turn on a
 * microtask once the hook under test has subscribed, the same shape
 * useAgentTurn's real transport delivers a replay in.
 */
export type ScriptedEvent = [type: string, data?: unknown]

/** A scripted event with an explicit SSE cursor (the frame's `id:`). */
export type ScriptedFrame = { id: number; type: string; data?: unknown }

export class ScriptedEventSource {
  static instances: ScriptedEventSource[] = []
  static script: ScriptedEvent[] = []
  url: string
  closed = false
  /** The last `id:` seen, which a real reconnect sends as `Last-Event-ID`. */
  lastEventId = ""
  onopen: (() => void) | null = null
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

  emit(type: string, data?: unknown, id?: number) {
    if (id !== undefined) this.lastEventId = String(id)
    const payload = data === undefined ? undefined : JSON.stringify(data)
    for (const fn of this.listeners.get(type) ?? [])
      fn({ data: payload, lastEventId: this.lastEventId } as MessageEvent)
  }

  /** Simulates a transport drop followed by the browser's own reconnect:
   * an open again, then the frames the server resumes with strictly after
   * `lastEventId`. */
  reconnect(frames: ScriptedFrame[]) {
    this.onopen?.()
    const cursor = Number(this.lastEventId || 0)
    for (const f of frames) if (f.id > cursor) this.emit(f.type, f.data, f.id)
  }
}
