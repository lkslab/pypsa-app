/**
 * Report prose, rendered. A closed markdown subset so writing a report is typing:
 * paragraphs, `- ` bullets, `#`/`##`/`###` headings, fenced code blocks, **bold**,
 * *italic*, `code`, and [text](https://url).
 *
 * Nothing else is markup. Anything that does not match — a stray asterisk, an
 * unclosed backtick, a tag, a `javascript:` link — renders as the characters that
 * were typed. That holds by construction rather than by sanitizing: this file
 * emits React elements, never HTML, so authored text has no path to becoming
 * markup and there is nothing to escape.
 *
 * Inline marks do not nest. `**a *b* **` is bold containing literal asterisks.
 * Fenced code blocks are verbatim: no inline formatting is applied inside.
 */
import type { ReactNode } from "react"

/** One pass, longest marker first, so `**` never loses to `*`. */
const INLINE = /\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|`([^`\n]+)`|\[([^\]\n]*)\]\(([^)\s]+)\)/g

/** `#`/`##` render as h3, `###` as h4. Anything past three hashes is not a heading. */
const HEADING = /^(#{1,3}) (.*)$/
const FENCE = "```"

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

type Run =
  | { kind: "bullets" | "paragraph"; lines: string[] }
  | { kind: "code"; lines: string[] }
  | { kind: "heading"; level: 3 | 4; text: string }

/**
 * Blank lines separate paragraphs; single newlines are kept as written, so a
 * report authored before any of this renders exactly as it did.
 */
export function renderMarkdown(text: string): ReactNode {
  return text
    .split(/\n{2,}/)
    .filter((chunk) => chunk !== "")
    .map((chunk, chunkIndex) => {
      const runs: Run[] = []
      // Lines buffered inside an open fence, or null when not fenced.
      let fence: string[] | null = null

      for (const line of chunk.split("\n")) {
        if (fence) {
          if (line.startsWith(FENCE)) {
            runs.push({ kind: "code", lines: fence })
            fence = null
          } else fence.push(line)
          continue
        }
        if (line.startsWith(FENCE)) {
          fence = []
          continue
        }

        const heading = HEADING.exec(line)
        if (heading) {
          runs.push({ kind: "heading", level: heading[1].length === 3 ? 4 : 3, text: heading[2] })
          continue
        }

        const kind = line.startsWith("- ") ? "bullets" : "paragraph"
        const open = runs.at(-1)
        if (open && open.kind === kind) open.lines.push(line)
        else runs.push({ kind, lines: [line] })
      }
      // An unclosed fence still renders as code rather than dropping the content.
      if (fence) runs.push({ kind: "code", lines: fence })

      return runs.map((run, runIndex) => {
        const key = `${chunkIndex}-${runIndex}`
        if (run.kind === "heading") {
          const Heading = run.level === 3 ? "h3" : "h4"
          return (
            <Heading key={key} className="mt-4 text-sm font-semibold tracking-tight">
              {renderInline(run.text, key)}
            </Heading>
          )
        }
        if (run.kind === "code")
          return (
            <pre key={key} className="overflow-x-auto rounded-md border bg-surface-low p-3 text-xs">
              <code>{run.lines.join("\n")}</code>
            </pre>
          )
        // Tailwind's preflight strips list markers, so the list asks for them back.
        return run.kind === "bullets" ? (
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
