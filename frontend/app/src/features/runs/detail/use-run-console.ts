import { useMemo, useRef } from "react"
import { isTerminalRun, useLogStream, useRunConsoleLines, type LogStatus } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import type { TaggedLine } from "./timeline-model"

const NONE: TaggedLine[] = []

function parseFrame(raw: string): TaggedLine | null {
  try {
    const line = JSON.parse(raw) as TaggedLine
    return typeof line?.n === "number" ? line : null
  } catch {
    return null
  }
}

/** A run's console as the server's tagged lines, from the SSE stream while live, else the loaded json. */
export function useRunConsole(
  run: RunResponse,
  enabled: boolean,
): {
  lines: TaggedLine[]
  live: boolean
  dropped: number
  status: LogStatus | "loading" | "done"
} {
  const terminal = isTerminalRun(run.status)
  const stream = useLogStream(enabled && !terminal ? `/api/v1/runs/${run.id}/logs` : null)
  const loaded = useRunConsoleLines(run.id, enabled && terminal)

  // Each raw frame is parsed once: a flush hands over the whole buffer again.
  const parsed = useRef(new Map<string, TaggedLine | null>())
  const streamed = useMemo(() => {
    const seen = new Map<string, TaggedLine | null>()
    const lines: TaggedLine[] = []
    for (const raw of stream.lines) {
      let line = seen.get(raw) ?? parsed.current.get(raw)
      if (line === undefined) line = parseFrame(raw)
      seen.set(raw, line)
      // A reconnect replays the stream from the start; only numbers past the last held line are new.
      if (line && (lines.length === 0 || line.n > lines[lines.length - 1]!.n)) lines.push(line)
    }
    parsed.current = seen
    return lines
  }, [stream.lines])

  if (!terminal) {
    // The ring buffer drops from the front, so the first held line's number says how many went.
    const dropped = streamed.length > 0 ? streamed[0]!.n - 1 : 0
    return { lines: streamed, live: true, dropped, status: stream.status }
  }
  return {
    lines: loaded.data ?? NONE,
    live: false,
    dropped: 0,
    status: loaded.isSuccess ? "done" : "loading",
  }
}
