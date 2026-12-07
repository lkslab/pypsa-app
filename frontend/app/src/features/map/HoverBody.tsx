/** A pick's text: a cell's place and value, or a feature's name, category and value. */
import type { CSSProperties } from "react"
import type { HoverValue, LayerHover, LegendItem } from "./layers/presentation"

function Quantity({ value }: { value: HoverValue }) {
  return (
    <>
      {value.number && <b className="font-semibold">{value.number}</b>}
      {value.unit && ` ${value.unit}`}
    </>
  )
}

function Category({ item }: { item: LegendItem }) {
  return (
    <div className="flex items-center gap-1.5">
      <span
        data-swatch
        className="size-2.5 shrink-0 rounded-sm bg-(--swatch)"
        style={{ "--swatch": item.color } as CSSProperties}
      />
      {item.label}
    </div>
  )
}

/** A pick's text: the name, then a cell's place, a feature's category or a pie's slices, and the value. */
export function HoverBody({ hover }: { hover: LayerHover }) {
  return (
    <>
      <div className="font-medium">{hover.name}</div>
      {hover.kind === "cell" && (
        <>
          <div className="text-muted-foreground">{hover.where}</div>
          {hover.category && <Category item={hover.category} />}
          {hover.value && (
            <div>
              <Quantity value={hover.value} />
            </div>
          )}
        </>
      )}
      {hover.kind === "feature" && (
        <>
          {hover.category && <Category item={hover.category} />}
          {hover.value && (
            <div>
              <Quantity value={hover.value} />
            </div>
          )}
        </>
      )}
      {hover.kind === "pie" && (
        <>
          <div className="text-muted-foreground">{hover.where}</div>
          <div>
            <Quantity value={hover.total} />
          </div>
          {hover.slices.map((slice) => (
            <div key={slice.item.label} className="flex items-center justify-between gap-3">
              <Category item={slice.item} />
              <span>
                <Quantity value={slice.value} />
              </span>
            </div>
          ))}
        </>
      )}
    </>
  )
}
