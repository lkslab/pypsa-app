/** The container `:::name ... :::`, nesting tracked line by line. */

export const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(\{[^\n]*\})?[ \t]*\n/
// Markers are whole lines, so stray `:::` junk or a four-colon fence is skipped.
const NESTED_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*$/
export const CONTAINER_CLOSE = /^:::[ \t]*$/
const FENCE_LINE = /^(?:```|~~~)/

/** The `:::name ... :::` construct at the start of `src`, ignoring markers inside fenced code. */
export function findContainer(
  src: string,
): { name: string; attrsText?: string; raw: string; inner: string } | null {
  const open = CONTAINER_OPEN.exec(src)
  if (!open) return null
  const name = open[1]
  const attrsText = open[2]
  const bodyStart = open[0].length

  let depth = 1
  let inFence = false
  let pos = bodyStart

  while (pos <= src.length) {
    const newlineIndex = src.indexOf("\n", pos)
    const lineEnd = newlineIndex === -1 ? src.length : newlineIndex
    const line = src.slice(pos, lineEnd)

    if (FENCE_LINE.test(line)) {
      inFence = !inFence
    } else if (!inFence) {
      if (CONTAINER_CLOSE.test(line)) {
        depth -= 1
        if (depth === 0) {
          const inner = src.slice(bodyStart, pos).replace(/\n$/, "")
          let end = lineEnd
          if (src[end] === "\n") end += 1
          return { name, attrsText, raw: src.slice(0, end), inner }
        }
      } else if (NESTED_OPEN.test(line)) {
        depth += 1
      }
    }

    if (newlineIndex === -1) break
    pos = newlineIndex + 1
  }
  return null
}
