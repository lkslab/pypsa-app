/**
 * Read-only text with a line-number gutter, the body of every file-like tab.
 * Past NUMBERED_MAX lines the gutter goes: a numbered grid that long is
 * slower than reading.
 */
const NUMBERED_MAX = 20_000

export function TextLines({ text }: { text: string }) {
  const lines = text.split("\n")
  if (lines.length > NUMBERED_MAX) {
    return <pre className="px-4 py-3 font-mono text-xs leading-5 whitespace-pre">{text}</pre>
  }
  return (
    <div className="grid grid-cols-[auto_1fr] px-2 py-3 font-mono text-xs leading-5">
      {lines.map((line, i) => (
        <div key={i} className="contents">
          <span className="pr-4 text-right text-muted-foreground/60 select-none tabular-nums">{i + 1}</span>
          <span className="whitespace-pre">{line}</span>
        </div>
      ))}
    </div>
  )
}
