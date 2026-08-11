/**
 * Report prose, rendered. A closed markdown subset so writing a report is typing:
 * paragraphs, `- ` bullets, **bold**, *italic*, `code`, and [text](https://url).
 *
 * Nothing else is markup. Anything that does not match — a stray asterisk, an
 * unclosed backtick, a tag, a `javascript:` link — renders as the characters that
 * were typed. That holds by construction rather than by sanitizing: this file
 * emits React elements, never HTML, so authored text has no path to becoming
 * markup and there is nothing to escape.
 *
 * Inline marks do not nest. `**a *b* **` is bold containing literal asterisks.
 */
import type { ReactNode } from "react"

/** One pass, longest marker first, so `**` never loses to `*`. */
const INLINE = /\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|`([^`\n]+)`|\[([^\]\n]*)\]\(([^)\s]+)\)/g

function renderInline(text: string, prefix: string): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0

  for (const match of text.matchAll(INLINE)) {
    const [raw, bold, italic, code, label, href] = match
    const at = match.index
    if (at > last) out.push(text.slice(last, at))
    last = at + raw.length
    const key = `${prefix}-${at}`

    if (bold !== undefined) out.push(<strong key={key}>{bold}</strong>)
    else if (italic !== undefined) out.push(<em key={key}>{italic}</em>)
    else if (code !== undefined)
      out.push(
        <code key={key} className="rounded-none bg-surface-low px-1 font-mono text-[0.9em]">
          {code}
        </code>,
      )
    // A link the browser would not be safe following is not a link, it is text.
    else if (/^https?:\/\//i.test(href))
      out.push(
        <a
          key={key}
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="underline decoration-border underline-offset-2 hover:decoration-foreground"
        >
          {label}
        </a>,
      )
    else out.push(raw)
  }

  if (last < text.length) out.push(text.slice(last))
  return out
}

/**
 * Blank lines separate paragraphs; single newlines are kept as written, so a
 * report authored before any of this renders exactly as it did.
 */
export function renderMarkdown(text: string): ReactNode {
  return text
    .split(/\n{2,}/)
    .filter((chunk) => chunk !== "")
    .map((chunk, chunkIndex) => {
      const runs: { bullets: boolean; lines: string[] }[] = []
      for (const line of chunk.split("\n")) {
        const bullets = line.startsWith("- ")
        const open = runs.at(-1)
        if (open && open.bullets === bullets) open.lines.push(line)
        else runs.push({ bullets, lines: [line] })
      }

      return runs.map((run, runIndex) => {
        const key = `${chunkIndex}-${runIndex}`
        // Tailwind's preflight strips list markers, so the list asks for them back.
        return run.bullets ? (
          <ul key={key} className="list-disc pl-5">
            {run.lines.map((line, i) => (
              <li key={i}>{renderInline(line.slice(2), `${key}-${i}`)}</li>
            ))}
          </ul>
        ) : (
          <p key={key} className="whitespace-pre-wrap">
            {renderInline(run.lines.join("\n"), key)}
          </p>
        )
      })
    })
}
