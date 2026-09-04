/**
 * The report as one editable text. Opening serializes once, and from then on the
 * editor text is the working truth, every pause parsing it back into the
 * document's update flow. The only inbound path is a content object this
 * component did not emit itself, which is a 409 adoption or a report switch,
 * and that resets the whole state.
 */
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react"
import { Compartment, EditorState, Prec, type Extension } from "@codemirror/state"
import { EditorView, keymap, lineNumbers } from "@codemirror/view"
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands"
import { markdown } from "@codemirror/lang-markdown"
import { autocompletion } from "@codemirror/autocomplete"
import { slashSource } from "./autocomplete"
import type { ChartBlock, KpiBlock, ReportContent } from "./blocks"
import type { AnnotatedFence } from "./document"
import { annotateDocument, parseDocument, scanDocument, serializeDocument } from "./document"
import { prosePreview } from "./prose-preview"
import { serializeFence } from "./source"
import { brokenFences, docParse, rowDecorations, WidgetRegistry } from "./widget-registry"
import { WidgetPortals } from "./widgets"

export interface ReportEditorHandle {
  replaceBlock(block: ChartBlock | KpiBlock): void
  jumpToSection(index: number): void
}

interface Props {
  networkIds: string[]
  content: ReportContent
  update: (fn: (content: ReportContent) => ReportContent) => void
  mode: "live" | "source"
  onEditBlock: (block: ChartBlock | KpiBlock) => void
}

const PARSE_DEBOUNCE = 300

/** A reading column, not a code pane. The text itself stays mono in both modes, since
 *  it is markdown either way, and the live widgets take the document's own type back. */
const theme = EditorView.theme({
  "&": { height: "100%", fontSize: "0.875rem" },
  // The wrapper owns the measure and the side gutters, so the content only pads vertically.
  ".cm-content": { fontFamily: "inherit", padding: "2rem 0" },
  ".cm-scroller": { lineHeight: "1.65", overflow: "auto" },
  "&.cm-focused": { outline: "none" },
  // A widget is the document, not the source of it, so it opts back out of mono.
  ".cm-report-row": { fontFamily: "var(--font-sans)" },
})

/**
 * A hidden row is one block widget, so CM6's own vertical motion steps over it
 * rather than into it. This puts the caret on the row's edge instead, which is
 * what makes the fences appear. Inside a revealed row the arrows are ordinary
 * again, and leaving it needs no help at all.
 */
function stepIntoRow(view: EditorView, dir: 1 | -1): boolean {
  const { text, rows } = docParse(view.state.doc)
  const { head } = view.state.selection.main
  if (rows.some((row) => head >= row.from && head <= row.to)) return false

  const line = view.state.doc.lineAt(head)
  const blank = (from: number, to: number) => !/\S/.test(text.slice(from, to))
  const target =
    dir === 1
      ? rows.find((row) => row.from >= line.to && blank(line.to, row.from))
      : rows.findLast((row) => row.to <= line.from && blank(row.to, line.from))
  if (!target) return false

  view.dispatch({ selection: { anchor: dir === 1 ? target.from : target.to }, scrollIntoView: true })
  return true
}

/** Above the default bindings, which would otherwise move the caret past the row. */
const revealKeymap = Prec.high(
  keymap.of([
    { key: "ArrowDown", run: (view) => stepIntoRow(view, 1) },
    { key: "ArrowUp", run: (view) => stepIntoRow(view, -1) },
  ]),
)

/**
 * The fences of a widget's row as the document now holds them, ids included.
 *
 * A widget is built once and reused for as long as its own text is unchanged, so the
 * offsets it captured have moved with every edit above it and only its key is still
 * true. Anything a click on a widget does has to start here.
 */
function currentFences(view: EditorView | null, content: ReportContent, key: string): AnnotatedFence[] {
  if (!view) return []
  const { text, rows } = docParse(view.state.doc)
  const row = rows.find((r) => r.key === key)
  if (!row) return []
  return annotateDocument(text, content).filter((f) => f.from >= row.from && f.to <= row.to)
}

/** Live renders its chart rows and its prose and reveals both. Source is the raw
 *  text with a gutter. */
const modeExtensions = (mode: Props["mode"], registry: WidgetRegistry): Extension[] =>
  mode === "source" ? [lineNumbers()] : [rowDecorations(registry), revealKeymap, prosePreview, brokenFences]

export const ReportEditor = forwardRef<ReportEditorHandle, Props>(function ReportEditor(
  { networkIds, content, update, mode, onEditBlock },
  ref,
) {
  const host = useRef<HTMLDivElement>(null)
  const registry = useRef(new WidgetRegistry())
  const viewRef = useRef<EditorView | null>(null)
  const modeCompartment = useRef(new Compartment())
  // The last content this editor emitted. Inbound props equal to it are echoes
  // of our own parse and must not reset the document under the caret.
  const emitted = useRef<ReportContent | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const latest = useRef(content)
  latest.current = content
  const updateRef = useRef(update)
  updateRef.current = update
  const modeRef = useRef(mode)
  modeRef.current = mode
  // The extension set, kept so an adoption can build a whole fresh state from it.
  const extensions = useRef<Extension[]>([])
  // Parses the text now if a debounce is still waiting on it. Anything that resolves
  // a block id has to run this first, or it resolves an id the document never gets.
  const flush = useRef(() => {})

  useEffect(() => {
    const parseNow = (view: EditorView) => {
      timer.current = null
      const next = parseDocument(view.state.doc.toString(), latest.current)
      emitted.current = next
      updateRef.current(() => next)
    }
    extensions.current = [
      history(),
      keymap.of([...defaultKeymap, ...historyKeymap]),
      markdown(),
      // The slash menu is the only completion here, so it overrides rather than joins.
      autocompletion({ override: [slashSource], icons: false }),
      EditorView.lineWrapping,
      theme,
      modeCompartment.current.of(modeExtensions(modeRef.current, registry.current)),
      EditorView.updateListener.of((u) => {
        if (!u.docChanged) return
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(() => parseNow(u.view), PARSE_DEBOUNCE)
      }),
    ]
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({ doc: serializeDocument(latest.current), extensions: extensions.current }),
    })
    viewRef.current = view
    flush.current = () => {
      if (!timer.current) return
      clearTimeout(timer.current)
      parseNow(view)
    }
    if (import.meta.env.MODE === "test") {
      ;(globalThis as Record<string, unknown>).__reportEditorView = view
    }
    return () => {
      // Leaving within the debounce must not cost the text. use-report flushes its
      // own save on unmount for the same reason.
      flush.current()
      view.destroy()
      viewRef.current = null
    }
    // Mount once. Content changes flow through the adoption effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    viewRef.current?.dispatch({
      effects: modeCompartment.current.reconfigure(modeExtensions(mode, registry.current)),
    })
  }, [mode])

  useEffect(() => {
    const view = viewRef.current
    if (!view || content === emitted.current) return
    const text = serializeDocument(content)
    if (text === view.state.doc.toString()) return
    // Someone else's document, or another report. It replaces this state whole
    // rather than editing into it, so undo cannot walk back into text the server
    // already refused and nothing here reparses what this editor did not write.
    if (timer.current) clearTimeout(timer.current)
    timer.current = null
    emitted.current = content
    view.setState(EditorState.create({ doc: text, extensions: extensions.current }))
    view.dispatch({
      effects: modeCompartment.current.reconfigure(modeExtensions(modeRef.current, registry.current)),
    })
  }, [content])

  useImperativeHandle(ref, () => ({
    replaceBlock(block) {
      const view = viewRef.current
      if (!view) return
      const fence = annotateDocument(view.state.doc.toString(), latest.current).find(
        (f) => f.id === block.id,
      )
      if (!fence) return
      view.dispatch({ changes: { from: fence.from, to: fence.to, insert: serializeFence(block) } })
    },
    jumpToSection(index) {
      const view = viewRef.current
      if (!view) return
      const tokens = scanDocument(view.state.doc.toString())
      // The rail indexes sections, this indexes headings, and the two differ by the
      // untitled leading section, which owns no heading line but the document's start.
      const virtual = tokens.length && tokens[0].kind !== "heading" ? 1 : 0
      const headings = tokens.filter((t) => t.kind === "heading")
      const anchor = index < virtual ? 0 : headings[index - virtual]?.from
      if (anchor === undefined) return
      view.dispatch({
        selection: { anchor },
        effects: EditorView.scrollIntoView(anchor, { y: "start" }),
      })
      view.focus()
    },
  }))

  return (
    <>
      <div ref={host} className="h-full" data-report-editor />
      {/* The widgets' contents live in this tree, not in a root of their own, so a
          chart inside the editor is the same component as one in the document. */}
      <WidgetPortals
        registry={registry.current}
        networkIds={networkIds}
        onEditBlock={(row, index) => {
          // A fence typed a moment ago still resolves against the content the parse
          // debounce has not delivered yet, and the dialog's save would then look up
          // an id nothing holds.
          flush.current()
          const fence = currentFences(viewRef.current, latest.current, row.key)[index]
          // Every id here is blank until it is looked up. parseFence describes a block
          // without claiming which one it is, and the dialog's save finds the fence by id.
          if (fence) onEditBlock({ ...fence.block, id: fence.id })
        }}
        onSource={(row, index) => {
          flush.current()
          const view = viewRef.current
          const fences = currentFences(view, latest.current, row.key)
          const fence = fences[index] ?? fences[0]
          if (!view || !fence) return
          view.dispatch({ selection: { anchor: fence.from }, scrollIntoView: true })
          view.focus()
        }}
      />
    </>
  )
})
