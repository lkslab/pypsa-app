import { useMemo } from "react"
import { isTerminalRun, useLogStream, useRunLogText, type LogStatus } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { tagLines, type TaggedLine } from "./timeline-model"

const NONE: string[] = []

/** A run's console as tagged lines, from the SSE stream while live, else the loaded text. */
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
  const text = useRunLogText(run.id, enabled && terminal)

  const lines = useMemo(() => {
    if (!terminal) return tagLines(stream.lines, stream.dropped + 1)
    // The log ends in a newline, which would otherwise count as an empty last line.
    const body = text.data?.replace(/\n$/, "")
    return tagLines(body ? body.split("\n") : NONE)
  }, [terminal, stream.lines, stream.dropped, text.data])

  if (!terminal) return { lines, live: true, dropped: stream.dropped, status: stream.status }
  return { lines, live: false, dropped: 0, status: text.isSuccess ? "done" : "loading" }
}
