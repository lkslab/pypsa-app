import { Fragment, type ReactNode } from "react"
import { matchRanges } from "./explorer-filter"

/** Wraps `text`'s case-insensitive matches against `query` in `<mark>`. Plain text when there is none. */
export function Highlight({ text, query }: { text: string; query: string }) {
  const ranges = matchRanges(text, query)
  if (ranges.length === 0) return <>{text}</>

  const parts: ReactNode[] = []
  let cursor = 0
  for (const [start, end] of ranges) {
    if (start > cursor) parts.push(<Fragment key={`t${cursor}`}>{text.slice(cursor, start)}</Fragment>)
    parts.push(
      <mark key={`m${start}`} className="rounded-xs bg-warning/30 text-inherit">
        {text.slice(start, end)}
      </mark>,
    )
    cursor = end
  }
  if (cursor < text.length) parts.push(<Fragment key={`t${cursor}`}>{text.slice(cursor)}</Fragment>)
  return <>{parts}</>
}
