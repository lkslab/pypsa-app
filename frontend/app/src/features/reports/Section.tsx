/**
 * A section: a heading, and its blocks packed into fractional-width rows.
 *
 * The heading is the anchor the table of contents scrolls to. Nothing here is
 * writable — reading a report is reading, and the text of it is authored in the
 * editor modes.
 */
import { Block } from "./Block"
import type { Section as SectionModel } from "./blocks"
import { packRows } from "./rows"

interface Props {
  networkIds: string[]
  section: SectionModel
  /** Reading position, shown in the rail and the contents list. */
  index: number
}

export function Section({ networkIds, section, index }: Props) {
  const blocks = section.blocks ?? []

  return (
    <section className="group/section relative scroll-mt-6" data-section={section.id}>
      <header className="mb-5 flex items-baseline gap-2 border-b border-border pb-2">
        <span
          aria-hidden
          className="font-mono text-[0.6875rem] leading-6 text-muted-foreground tabular-nums"
        >
          {String(index + 1).padStart(2, "0")}
        </span>
        <h2 id={section.id} className="min-w-0 flex-1 text-base font-medium tracking-tight">
          {section.title}
        </h2>
      </header>

      <div className="flex flex-col gap-y-10">
        {packRows(blocks.map((block) => ({ block, width: block.width }))).map((row) => (
          <div key={row[0].block.id} className="flex flex-col gap-8 md:flex-row">
            {row.map(({ block }) => (
              <div
                key={block.id}
                // The row is the flex container, so the width is a basis the block
                // shrinks from. Stacked below md the percentage has no definite main
                // size to resolve against and falls back to auto.
                style={{ flexBasis: `${block.width * 100}%` }}
                className="min-w-0"
              >
                {/* No actions, so a block keeps only its read affordances here. */}
                <Block networkIds={networkIds} block={block} />
              </div>
            ))}
          </div>
        ))}
      </div>
    </section>
  )
}
