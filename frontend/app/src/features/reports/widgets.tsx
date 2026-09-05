/**
 * Chart and metric rows in Live Preview. The reveal unit is the row. A caret
 * outside renders the row as one widget, a caret inside removes the widget and
 * leaves both fences as ordinary text. The rendered and editable states never
 * coexist, so there is no seam between side-by-side charts.
 *
 * Widgets carry no React roots of their own. Each mounts an empty host div and
 * a registry lifts it into the app's tree through createPortal, so charts keep
 * the query client, carrier colors and theme they have everywhere else.
 *
 * The reveal rule and the host registry itself live in `widget-registry.ts`,
 * so this file only exports components (Fast Refresh boundary).
 */
import { useSyncExternalStore } from "react"
import { createPortal } from "react-dom"
import type { RowSpec, WidgetRegistry } from "./widget-registry"
import { Block } from "./Block"

export function WidgetPortals({
  registry,
  networkIds,
  onEditBlock,
  onSource,
}: {
  registry: WidgetRegistry
  networkIds: string[]
  /** By position, not by value: the row a widget holds is only a key by the time it is clicked. */
  onEditBlock: (row: RowSpec, index: number) => void
  onSource: (row: RowSpec, index: number) => void
}) {
  const hosts = useSyncExternalStore(registry.subscribe, registry.snapshot)
  return (
    <>
      {hosts.map(({ el, row }) =>
        createPortal(
          <div
            className="flex gap-8 py-2"
            // The widget swallows CM6's own click handling, so without this the
            // browser drops the caret on the text beside the row and nothing
            // reveals. A press on the block itself is a request for its source;
            // one on a control, or inside a chart's plot, is not.
            onMouseDown={(e) => {
              const target = e.target as HTMLElement
              if (target.closest("button, a, canvas, .js-plotly-plot")) return
              e.preventDefault()
              const index = Array.from(e.currentTarget.children).findIndex((c) => c.contains(target))
              onSource(row, Math.max(0, index))
            }}
          >
            {row.blocks.map((block, i) => (
              <div key={`${row.key}-${i}`} className="min-w-0" style={{ flexBasis: `${(block.width ?? 1) * 100}%` }}>
                <Block
                  networkIds={networkIds}
                  block={block}
                  onEdit={() => onEditBlock(row, i)}
                  onSource={() => onSource(row, i)}
                />
              </div>
            ))}
          </div>,
          el,
          row.key,
        ),
      )}
    </>
  )
}
