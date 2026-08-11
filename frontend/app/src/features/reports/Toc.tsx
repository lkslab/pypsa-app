/**
 * The contents rail. Follows the reader rather than the other way round: the
 * section currently in the upper part of the viewport is the one marked, so the
 * rail answers "where am I" while scrolling and "take me there" on click.
 *
 * Hidden until the document's own column is wide enough to spare the width — the
 * container, not the window, since the document also renders in half a split.
 */
import { useEffect, useState, type RefObject } from "react"
import { cn } from "@/lib/utils"
import type { Section } from "./blocks"

/**
 * The same rail for the editor modes, where there are no h2 anchors to observe
 * and a jump is a caret move. Titles come from the document, so a heading typed
 * a moment ago is already listed.
 */
export function TocList({
  sections,
  onJump,
}: {
  sections: { id: string; title: string }[]
  onJump: (index: number) => void
}) {
  if (!sections.length) return null

  return (
    <nav
      aria-label="Report contents"
      className="@4xl:block sticky top-0 hidden w-44 shrink-0 self-start py-8 print:hidden"
    >
      <p className="mb-2 font-mono text-[0.6875rem] tracking-wide text-muted-foreground uppercase">
        Contents
      </p>
      <ol className="flex flex-col">
        {sections.map((section, index) => (
          <li key={section.id}>
            <button
              onClick={() => onJump(index)}
              className="flex w-full items-baseline gap-2 border-l border-border py-1 pl-2 text-left text-xs text-muted-foreground transition-colors hover:text-foreground"
            >
              <span className="font-mono text-[0.6875rem] tabular-nums">
                {String(index + 1).padStart(2, "0")}
              </span>
              <span className="truncate">{section.title || "Untitled"}</span>
            </button>
          </li>
        ))}
      </ol>
    </nav>
  )
}

export function Toc({
  sections,
  scrollRef,
}: {
  sections: Section[]
  /** The report's own scroll container, which is the observer's viewport. */
  scrollRef: RefObject<HTMLElement | null>
}) {
  const [active, setActive] = useState<string | null>(null)
  const ids = sections.map((s) => s.id).join(",")

  useEffect(() => {
    const root = scrollRef.current
    if (!root || !ids) return

    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting)
        if (visible.length) setActive(visible[0].target.id)
      },
      // A band across the top of the container: a heading counts as "here" once
      // it has reached the reading position, not when it first peeks in.
      { root, rootMargin: "-10% 0px -75% 0px", threshold: 0 },
    )

    for (const id of ids.split(",")) {
      const heading = root.querySelector(`h2[id="${CSS.escape(id)}"]`)
      if (heading) observer.observe(heading)
    }
    return () => observer.disconnect()
  }, [ids, scrollRef])

  if (!sections.length) return null

  return (
    <nav
      aria-label="Report contents"
      className="@4xl:block sticky top-0 hidden w-44 shrink-0 self-start pt-1 print:hidden"
    >
      <p className="mb-2 font-mono text-[0.6875rem] tracking-wide text-muted-foreground uppercase">
        Contents
      </p>
      <ol className="flex flex-col">
        {sections.map((section, index) => {
          const current = active ? section.id === active : index === 0
          return (
            <li key={section.id}>
              <button
                onClick={() => {
                  const heading = scrollRef.current?.querySelector(`h2[id="${CSS.escape(section.id)}"]`)
                  heading?.scrollIntoView({ behavior: "smooth", block: "start" })
                  setActive(section.id)
                }}
                className={cn(
                  "flex w-full items-baseline gap-2 border-l py-1 pl-2 text-left text-xs transition-colors",
                  current
                    ? "border-primary text-foreground"
                    : "border-border text-muted-foreground hover:text-foreground",
                )}
              >
                <span className="font-mono text-[0.6875rem] tabular-nums">
                  {String(index + 1).padStart(2, "0")}
                </span>
                <span className="truncate">{section.title || "Untitled"}</span>
              </button>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
