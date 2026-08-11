/**
 * The document itself: a reading column with the contents rail beside it.
 *
 * One scroll container, so the rail's scroll-spy has a viewport to observe and
 * the print stylesheet has one element to unclip. Read only by construction —
 * every affordance here is a way of looking at a block, not of changing it.
 */
import { useRef } from "react"
import { Section } from "./Section"
import { Toc } from "./Toc"
import type { ReportContent } from "./blocks"

interface Props {
  networkIds: string[]
  reportName: string
  content: ReportContent
}

export function ReportDocument({ networkIds, reportName, content }: Props) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const sections = content.sections ?? []

  return (
    <div
      ref={scrollRef}
      className="@container h-full overflow-y-auto print:h-auto print:overflow-visible"
    >
      {/* The rail sits beside the reading column rather than inside it, so the
          column keeps its measure whatever the window does. */}
      <div className="mx-auto flex w-full max-w-[1320px] gap-10 px-8 py-8 print:max-w-none print:px-0">
        <div className="min-w-0 max-w-[1100px] flex-1">
          <h1 className="text-xl font-medium tracking-tight">{reportName}</h1>

          <div className="mt-12 flex flex-col gap-14">
            {sections.map((section, index) => (
              <Section key={section.id} networkIds={networkIds} section={section} index={index} />
            ))}
          </div>

          {!sections.length && (
            <p className="mt-12 text-sm text-muted-foreground">This report has no sections yet.</p>
          )}
        </div>

        <Toc sections={sections} scrollRef={scrollRef} />
      </div>
    </div>
  )
}
