import { code } from "@streamdown/code"
import { useEffect, useRef } from "react"
import { Streamdown } from "streamdown"
import { cn } from "@/lib/utils"

// Shiki lives behind streamdown's code plugin since v2. Its default pair is
// [github-light, github-dark] and every token carries both colors, so the
// `dark:` variant on `.dark` picks the right one without a theme prop here.
const plugins = { code }

// Download control adds noise in chat. Tables stay plain markdown: no
// copy/download/fullscreen toolbar (complex tables are a future concept).
const controls = {
  code: { download: false },
  table: { copy: false, download: false, fullscreen: false },
}

interface ResponseProps {
  children: string
  className?: string
}

/** Markdown for assistant prose. Safe to feed a half-finished stream. */
function Response({ children, className }: ResponseProps) {
  const ref = useRef<HTMLDivElement>(null)

  // Tag single-line code blocks so the language label can yield to the copy
  // button only where they would overlap. Re-runs as the stream mutates the DOM.
  useEffect(() => {
    const root = ref.current
    if (!root) return
    const mark = () => {
      const bodies = root.querySelectorAll(
        '[data-streamdown="code-block-body"]',
      )
      for (const el of Array.from(bodies)) {
        const text = (el.textContent ?? "").replace(/\n+$/, "")
        el.toggleAttribute("data-single-line", !text.includes("\n"))
      }
    }
    mark()
    const observer = new MutationObserver(mark)
    observer.observe(root, {
      childList: true,
      subtree: true,
      characterData: true,
    })
    return () => observer.disconnect()
  }, [children])

  return (
    <div
      ref={ref}
      data-slot="ai-response"
      className={cn("text-sm leading-relaxed break-words", className)}
    >
      <Streamdown
        parseIncompleteMarkdown
        lineNumbers={false}
        plugins={plugins}
        controls={controls}
      >
        {children}
      </Streamdown>
    </div>
  )
}

export { Response }
