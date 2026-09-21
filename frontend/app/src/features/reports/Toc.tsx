/**
 * The floating table of contents: H2/H3 titles built from the editor's own
 * heading nodes, kept in step by subscribing to its `transaction` event
 * rather than `update` — `update` skips a transaction dispatched with
 * `emitUpdate: false` (`preventUpdate` under the hood), which is exactly how
 * `use-report-doc.ts` replaces the doc on conflict adoption, deliberately,
 * so that doesn't re-arm a save. `transaction` fires for every dispatch
 * regardless, so the toc still notices the doc changed under it. Floats
 * at the right edge from 1,280px (`.report-toc` in `index.css` — design-lint
 * bans Tailwind's `xl:` variant, so the breakpoint is a plain media query
 * there rather than a class on this component) and stays out of the DOM
 * entirely below it or when the document carries no headings — there is no
 * permanent rail. Positioned `absolute` against `ReportEditor`'s own
 * `relative` root (the report pane), not `fixed` against the viewport — a
 * viewport-fixed nav floats over the assistant side panel at 1,280px instead
 * of hugging the report pane's own right edge. That root spans the whole
 * pane outside the scrolling body, so centering still tracks the pane while
 * the document scrolls, same as `fixed` did against the viewport.
 * Collapsed it reads as tick marks; hovering expands each into its title,
 * which jumps the editor's scroll position to that heading.
 */
import { useEffect, useState } from "react"
import type { Editor, EditorEvents } from "@tiptap/core"
import { cn } from "@/lib/utils"

interface TocHeading {
  /** The heading node's own document position — stable enough as a React key
   *  across a resync, and what a click jumps to. */
  pos: number
  level: 2 | 3
  text: string
}

function collectHeadings(editor: Editor): TocHeading[] {
  const headings: TocHeading[] = []
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "heading" && (node.attrs.level === 2 || node.attrs.level === 3)) {
      headings.push({ pos, level: node.attrs.level as 2 | 3, text: node.textContent })
    }
    return true
  })
  return headings
}

export function Toc({ editor }: { editor: Editor }) {
  const [headings, setHeadings] = useState<TocHeading[]>(() => collectHeadings(editor))
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    const resync = () => setHeadings(collectHeadings(editor))
    // Gated on docChanged, not just any dispatch — a caret move or a
    // selection drag fires "transaction" too, and re-walking the whole doc
    // for those would be pure waste on every such event.
    const onTransaction = ({ transaction }: EditorEvents["transaction"]) => {
      if (transaction.docChanged) resync()
    }
    resync()
    editor.on("transaction", onTransaction)
    return () => {
      editor.off("transaction", onTransaction)
    }
  }, [editor])

  if (headings.length === 0) return null

  const jumpTo = (heading: TocHeading) => {
    const dom = editor.view.nodeDOM(heading.pos)
    const el = dom instanceof HTMLElement ? dom : (dom?.parentElement ?? null)
    el?.scrollIntoView({ behavior: "smooth", block: "start" })
    editor.chain().setTextSelection(heading.pos + 1).run()
  }

  return (
    <nav
      aria-label="Table of contents"
      className="report-toc absolute top-1/2 right-4 z-20 -translate-y-1/2"
      onMouseEnter={() => setExpanded(true)}
      onMouseLeave={() => setExpanded(false)}
    >
      <ul className="flex flex-col items-end gap-1.5">
        {headings.map((heading) => (
          <li key={heading.pos}>
            <button
              type="button"
              onClick={() => jumpTo(heading)}
              className="flex max-w-48 items-center gap-2 rounded-full py-0.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <span
                className={cn(
                  "truncate transition-all duration-150",
                  expanded ? "max-w-40 opacity-100" : "max-w-0 opacity-0",
                )}
              >
                {heading.text || "Untitled"}
              </span>
              <span
                aria-hidden="true"
                className={cn(
                  "h-px shrink-0 rounded-full bg-current transition-all duration-150",
                  heading.level === 3 ? "w-2.5" : "w-4",
                )}
              />
            </button>
          </li>
        ))}
      </ul>
    </nav>
  )
}
