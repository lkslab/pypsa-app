/**
 * Markdown that reads as its meaning until the caret arrives. Markers hide and
 * the content styles while the selection is outside the node, literal text once
 * it is inside. The same reveal rule the chart rows follow.
 *
 * Fences are the rows' business, so this field never enters one, revealed or not.
 * Links stay literal for now.
 */
import { syntaxTree } from "@codemirror/language"
import { RangeSetBuilder, StateEffect, StateField, type EditorState } from "@codemirror/state"
import { Decoration, type DecorationSet, EditorView, WidgetType } from "@codemirror/view"

const hide = Decoration.replace({})
const mark = (cls: string) => Decoration.mark({ class: cls })

// The caret-reveal should only apply while the editor is focused, otherwise the
// initial caret at offset 0 reveals the first heading raw before anyone edits.
// Absent (state-only tests), reveal stays on so the field is testable without a view.
const setFocus = StateEffect.define<boolean>()
const focusField = StateField.define<boolean>({
  create: () => false,
  update(value, tr) {
    for (const e of tr.effects) if (e.is(setFocus)) return e.value
    return value
  },
})
const focusWatcher = EditorView.focusChangeEffect.of((_state, focusing) => setFocus.of(focusing))

class Bullet extends WidgetType {
  eq() {
    return true
  }
  toDOM() {
    const el = document.createElement("span")
    el.textContent = "•"
    return el
  }
}
const bullet = Decoration.replace({ widget: new Bullet() })

/** Marker width per inline node, the same on both ends. */
const INLINE: Record<string, { width: number; class: string }> = {
  StrongEmphasis: { width: 2, class: "cm-rp-strong" },
  Emphasis: { width: 1, class: "cm-rp-em" },
  InlineCode: { width: 1, class: "cm-rp-code" },
}

function build(state: EditorState): DecorationSet {
  const { from: selFrom, to: selTo } = state.selection.main
  const builder = new RangeSetBuilder<Decoration>()
  // Default true when the focus field is absent (state-only tests keep revealing).
  const focused = state.field(focusField, false) ?? true
  const touched = (from: number, to: number) => focused && selFrom <= to && selTo >= from
  // A marker plus its content, skipping the content when there is none.
  const wrap = (from: number, to: number, width: number, cls: string) => {
    if (to - from < width * 2) return
    builder.add(from, from + width, hide)
    if (from + width < to - width) builder.add(from + width, to - width, mark(cls))
    builder.add(to - width, to, hide)
  }

  syntaxTree(state).iterate({
    enter(node) {
      if (node.name === "FencedCode" || node.name === "CodeBlock") return false
      if (node.name === "ATXHeading2") {
        // The reveal is the line, so the marker cannot flicker as the caret crosses it.
        const line = state.doc.lineAt(node.from)
        if (touched(line.from, line.to)) return false
        // Lezer is looser than the dialect, which reads `^## ` and nothing else. A
        // quoted or indented marker is prose here as it is in the reading view.
        if (node.from !== line.from) return false
        if (state.doc.sliceString(node.from, node.from + 3) !== "## ") return false
        builder.add(node.from, node.from + 3, hide)
        if (node.from + 3 < node.to) builder.add(node.from + 3, node.to, mark("cm-rp-h2"))
        return false
      }
      if (touched(node.from, node.to)) return undefined
      const inline = INLINE[node.name]
      if (inline) {
        wrap(node.from, node.to, inline.width, inline.class)
        return false
      }
      // A nested dash is literal text in the reading view, so it stays one here too.
      if (
        node.name === "ListMark" &&
        state.doc.sliceString(node.from, node.to) === "-" &&
        node.from === state.doc.lineAt(node.from).from
      ) {
        builder.add(node.from, node.to, bullet)
      }
      return undefined
    },
  })
  return builder.finish()
}

export const prosePreviewField = StateField.define<DecorationSet>({
  create: build,
  update(deco, tr) {
    // The reveal follows the caret as much as the text, so both rebuild it. A long
    // report parses in slices, and the tree growing is a third reason to rebuild.
    // build() walks the whole syntax tree per caret move; scope the
    // decoration to the viewport if a long report ever feels slow to type in
    if (
      tr.docChanged ||
      tr.selection ||
      tr.effects.some((e) => e.is(setFocus)) ||
      syntaxTree(tr.state) !== syntaxTree(tr.startState)
    ) {
      return build(tr.state)
    }
    return deco
  },
  provide: (f) => EditorView.decorations.from(f),
})

const prosePreviewTheme = EditorView.theme({
  ".cm-rp-strong": { fontWeight: "600" },
  ".cm-rp-em": { fontStyle: "italic" },
  ".cm-rp-code": { fontFamily: "var(--font-mono, monospace)", fontSize: "0.9em" },
  ".cm-rp-h2": { fontSize: "1.125rem", fontWeight: "500", letterSpacing: "-0.01em" },
})

export const prosePreview = [focusField, focusWatcher, prosePreviewField, prosePreviewTheme]

export interface ProseDeco {
  from: number
  to: number
  kind: "hidden" | "styled" | "widget"
  class?: string
}

/** Test probe: what the field currently hides, styles and stands in for. */
export function proseDecorationsIn(state: EditorState): ProseDeco[] {
  const out: ProseDeco[] = []
  const iter = state.field(prosePreviewField).iter()
  while (iter.value) {
    const spec = iter.value.spec as { widget?: unknown; class?: string }
    out.push({
      from: iter.from,
      to: iter.to,
      kind: spec.widget ? "widget" : spec.class ? "styled" : "hidden",
      ...(spec.class ? { class: spec.class } : {}),
    })
    iter.next()
  }
  return out
}
