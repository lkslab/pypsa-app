// jsdom ships no AnimationEvent, so React would listen for the webkit-prefixed
// names and `fireEvent.animationEnd` would never reach an `onAnimationEnd`.
// Imported first in setup.ts, since react-dom probes for it once when it loads.
globalThis.AnimationEvent ??= class extends Event {
  readonly animationName: string
  readonly elapsedTime: number
  readonly pseudoElement: string
  constructor(type: string, init: AnimationEventInit = {}) {
    super(type, init)
    this.animationName = init.animationName ?? ""
    this.elapsedTime = init.elapsedTime ?? 0
    this.pseudoElement = init.pseudoElement ?? ""
  }
} as typeof AnimationEvent
