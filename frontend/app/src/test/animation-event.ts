// Without AnimationEvent react-dom listens for webkit-prefixed names, so this must load before it.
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
