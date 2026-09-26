/**
 * Shared editorial chrome around a chart's canvas, title and subtitle above, a caption and
 * a source line below. `children` is the canvas itself (a chart, or a loading/error
 * stand-in the same size). Shared with the figure node, nothing here is plot-specific.
 *
 * A frame attr overrides its kind's own default. A field that still resolves to nothing
 * renders nothing at all while the node isn't selected, no empty line taking up space, and
 * shows a ghost placeholder inviting the reader to type one once selected. Editing is never
 * on offer when the document itself is read-only (`editable` false), since there's nothing
 * to write it back to.
 *
 * `null` (or an absent attr) means "inherit the default"; an explicit empty string means
 * "none": a Findings block writes `title=""` so the headline above the chart is not
 * repeated inside the frame. Clearing a field by hand writes `null`, so the default comes
 * back, which is the reset a reader expects.
 */
import type { ReactNode } from "react"
import { cn } from "@/lib/utils"

export interface ChartFrameAttrs {
  title?: string | null
  subtitle?: string | null
  caption?: string | null
  source?: string | null
}

export interface ChartFrameDefaults {
  title?: string | null
  subtitle?: string | null
  /** A figure bundle's own `meta.json` caption, a plot kind has no equivalent
   * (the registry's `frame_defaults` carries no caption), so a plot chart's
   * defaults never set this. */
  caption?: string | null
  /** The plot registry's own unit for the rendered frame, not shown by
   * name here, kept only so a caller can pass `frame_defaults` straight
   * through without picking it apart. */
  unit?: string | null
  /** The kind's own wording for the source line, composed by the caller before the
   * `Source: ` label this frame adds. ChartFrame stays agnostic of what that line means
   * for a given node kind, a figure node's default reads nothing like a plot's. */
  source?: string | null
}

type FieldKey = "title" | "subtitle" | "caption" | "source"

const PLACEHOLDERS: Record<FieldKey, string> = {
  title: "Add a title…",
  subtitle: "Add a subtitle…",
  caption: "Add a caption…",
  source: "Add a source…",
}

function Field({
  field,
  rawValue,
  resolvedValue,
  editable,
  selected,
  className,
  style,
  prefix,
  onChange,
}: {
  field: FieldKey
  /** The directive's own attr, with no default folded in, what the input
   * edits. Falling back to the resolved value here would make an override
   * unclearable, emptying the input writes `null`, which immediately
   * resolves back to the kind default and re-fills the input with it before
   * the user's next keystroke ever lands. */
  rawValue: string | null | undefined
  /** `rawValue` with the kind default folded in, what a non-editing read
   * shows, and what the editing input's placeholder ghosts when there's a
   * default to show. */
  resolvedValue: string | null | undefined
  editable: boolean
  selected: boolean
  className: string
  style?: React.CSSProperties
  prefix?: string
  onChange: (value: string) => void
}) {
  if (editable && selected) {
    return (
      <div className={cn(className, "flex items-baseline gap-1")} style={style}>
        {prefix && <span className="shrink-0">{prefix}</span>}
        <input
          aria-label={field}
          className="w-full min-w-0 border-none bg-transparent outline-none placeholder:text-muted-foreground/60"
          value={rawValue ?? ""}
          placeholder={resolvedValue || PLACEHOLDERS[field]}
          onChange={(e) => onChange(e.target.value)}
        />
      </div>
    )
  }
  if (!resolvedValue) return null
  return (
    <div className={className} style={style}>
      {prefix}
      {resolvedValue}
    </div>
  )
}

export function ChartFrame({
  frame,
  defaults,
  selected,
  editable,
  onFrameChange,
  children,
}: {
  frame: ChartFrameAttrs
  defaults: ChartFrameDefaults
  selected: boolean
  editable: boolean
  onFrameChange: (patch: Partial<ChartFrameAttrs>) => void
  children: ReactNode
}) {
  const title = frame.title ?? defaults.title
  const subtitle = frame.subtitle ?? defaults.subtitle
  const caption = frame.caption ?? defaults.caption
  const source = frame.source ?? defaults.source

  const patch = (key: FieldKey) => (value: string) => onFrameChange({ [key]: value || null })

  return (
    <div className="my-3" data-selected={selected || undefined}>
      <Field
        field="title"
        rawValue={frame.title}
        resolvedValue={title}
        editable={editable}
        selected={selected}
        className="text-sm font-semibold text-foreground"
        onChange={patch("title")}
      />
      <Field
        field="subtitle"
        rawValue={frame.subtitle}
        resolvedValue={subtitle}
        editable={editable}
        selected={selected}
        className="text-muted-foreground text-caption"
        onChange={patch("subtitle")}
      />
      <div className="my-1">{children}</div>
      <Field
        field="caption"
        rawValue={frame.caption}
        resolvedValue={caption}
        editable={editable}
        selected={selected}
        className="text-muted-foreground text-caption"
        onChange={patch("caption")}
      />
      <Field
        field="source"
        rawValue={frame.source}
        resolvedValue={source}
        editable={editable}
        selected={selected}
        className="text-muted-foreground text-caption"
        prefix="Source: "
        onChange={patch("source")}
      />
    </div>
  )
}
