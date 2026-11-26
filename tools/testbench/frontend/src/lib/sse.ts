/**
 * A fetch-body SSE parser, since `EventSource` can't POST and the
 * compose/sim-reply routes are POSTs that answer `text/event-stream`, so the
 * composer reads the stream by hand instead. Frames are separated by a blank
 * line, each carrying an `event:` line and one or more `data:` lines (joined
 * with `\n` per the SSE spec). A frame with no `data:` line is dropped rather
 * than handed to the caller as an empty one.
 */

async function readFrame(frame: string, onFrame: (event: string, data: unknown) => void): Promise<void> {
  let event = "message"
  const dataLines: string[] = []
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim()
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim())
  }
  if (dataLines.length === 0) return
  onFrame(event, JSON.parse(dataLines.join("\n")) as unknown)
}

/** Read `response`'s body as SSE, calling `onFrame` for each complete frame,
 * in order, until the body ends. A response with no body resolves immediately. */
export async function readSse(response: Response, onFrame: (event: string, data: unknown) => void): Promise<void> {
  const reader = response.body?.getReader()
  if (!reader) return

  const decoder = new TextDecoder()
  let buffer = ""
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let boundary = buffer.indexOf("\n\n")
      while (boundary !== -1) {
        const frame = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        await readFrame(frame, onFrame)
        boundary = buffer.indexOf("\n\n")
      }
    }
    if (buffer.trim()) await readFrame(buffer, onFrame)
  } finally {
    reader.releaseLock()
  }
}
