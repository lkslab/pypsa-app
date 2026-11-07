/**
 * Syntax highlighting for every code block, as inline decorations over shiki tokens carrying
 * both theme colors. A block renders plain until its grammar loads, then every block refreshes.
 */
import { Extension } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import { Plugin, PluginKey, type Transaction } from "@tiptap/pm/state"
import { AttrStep } from "@tiptap/pm/transform"
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view"
import { createHighlighterCore, type HighlighterCore } from "shiki/core"
import { createJavaScriptRegexEngine } from "shiki/engine/javascript"
import { bundledLanguages } from "shiki/langs"
import { bundledThemes } from "shiki/themes"
import { DIFF_THEME } from "@/lib/diff-theme"

const CODE_BLOCK = "codeBlock"

const key = new PluginKey<DecorationSet>("codeHighlight")

let highlighter: HighlighterCore | null = null
let highlighterLoad: Promise<HighlighterCore> | null = null
const languageLoads = new Map<string, Promise<void>>()
const failedLanguages = new Set<string>()

function loadHighlighter(): Promise<HighlighterCore> {
  highlighterLoad ??= createHighlighterCore({
    themes: [bundledThemes[DIFF_THEME.light], bundledThemes[DIFF_THEME.dark]],
    langs: [],
    engine: createJavaScriptRegexEngine({ forgiving: true }),
  }).then((h) => (highlighter = h))
  return highlighterLoad
}

function loadLanguage(lang: string): Promise<void> {
  let load = languageLoads.get(lang)
  if (!load) {
    const grammar = bundledLanguages[lang as keyof typeof bundledLanguages]
    // Marked failed when still not loaded, else its refresh would request it forever.
    load = (grammar ? loadHighlighter().then((h) => h.loadLanguage(grammar)) : Promise.resolve())
      .catch((error: unknown) => {
        console.warn(`code highlighting: failed to load ${lang}`, error)
      })
      .then(() => {
        if (!highlighter?.getLoadedLanguages().includes(lang)) failedLanguages.add(lang)
      })
    languageLoads.set(lang, load)
  }
  return load
}

/** The shiki language for a block's info string, `{python} echo=false` and `Python` both give `python`. */
export function highlightLanguage(language: string | null | undefined): string | null {
  const info = language?.trim() ?? ""
  const cell = /^\{([^}\s]*)\}/.exec(info)
  const name = (cell ? cell[1] : info.split(/\s+/)[0]).toLowerCase()
  return name || null
}

/** Decorations for one code block at `pos`, or null when its grammar is not loaded yet. */
function blockDecorations(node: PMNode, pos: number, lang: string | null): Decoration[] | null {
  if (!lang || failedLanguages.has(lang)) return []
  if (!highlighter?.getLoadedLanguages().includes(lang)) return null
  const { tokens } = highlighter.codeToTokens(node.textContent, {
    lang,
    themes: DIFF_THEME,
    defaultColor: false,
  })
  const out: Decoration[] = []
  for (const token of tokens.flat()) {
    const style = Object.entries(token.htmlStyle ?? {})
      .map(([prop, value]) => `${prop}:${value}`)
      .join(";")
    if (!style || !token.content) continue
    const from = pos + 1 + token.offset
    out.push(Decoration.inline(from, from + token.content.length, { style }))
  }
  return out
}

/** Ranges of the final doc the transaction's steps wrote to, attr-only steps included. */
function touchedRanges(tr: Transaction): [number, number][] {
  const ranges: [number, number][] = []
  tr.steps.forEach((step, i) => {
    const rest = tr.mapping.slice(i + 1)
    if (step instanceof AttrStep) {
      const pos = rest.map(step.pos)
      ranges.push([pos, pos + 1])
    }
    step.getMap().forEach((_oldStart, _oldEnd, start, end) => {
      ranges.push([rest.map(start, -1), rest.map(end, 1)])
    })
  })
  return ranges
}

export const CodeHighlight = Extension.create({
  name: "codeHighlight",

  addProseMirrorPlugins() {
    // Languages this editor met before their grammar loaded, drained by the view hook.
    const pending = new Set<string>()

    const decorate = (
      set: DecorationSet,
      doc: PMNode,
      node: PMNode,
      pos: number,
    ): DecorationSet => {
      const lang = highlightLanguage(node.attrs.language as string | null)
      const stale = set.find(pos, pos + node.nodeSize)
      const next = blockDecorations(node, pos, lang)
      if (next === null && lang) pending.add(lang)
      return set.remove(stale).add(doc, next ?? [])
    }

    const decorateAll = (doc: PMNode): DecorationSet => {
      let set = DecorationSet.empty
      doc.descendants((node, pos) => {
        if (node.type.name !== CODE_BLOCK) return true
        set = decorate(set, doc, node, pos)
        return false
      })
      return set
    }

    return [
      new Plugin<DecorationSet>({
        key,
        state: {
          init: (_config, state) => decorateAll(state.doc),
          apply: (tr, set) => {
            if ((tr.getMeta(key) as { refresh?: boolean } | undefined)?.refresh)
              return decorateAll(tr.doc)
            if (!tr.docChanged) return set
            let next = set.map(tr.mapping, tr.doc)
            const seen = new Set<number>()
            for (const [from, to] of touchedRanges(tr)) {
              tr.doc.nodesBetween(
                Math.max(0, from),
                Math.min(to, tr.doc.content.size),
                (node, pos) => {
                  if (node.type.name !== CODE_BLOCK) return true
                  if (!seen.has(pos)) {
                    seen.add(pos)
                    next = decorate(next, tr.doc, node, pos)
                  }
                  return false
                },
              )
            }
            return next
          },
        },
        props: {
          decorations: (state) => key.getState(state),
        },
        view: (editorView: EditorView) => {
          let destroyed = false
          const request = (langs: Iterable<string>) => {
            for (const lang of langs) {
              void loadLanguage(lang).then(() => {
                if (destroyed) return
                editorView.dispatch(editorView.state.tr.setMeta(key, { refresh: true }))
              })
            }
          }
          const drain = () => {
            const langs = [...pending]
            pending.clear()
            request(langs)
          }
          // A reconfigure re-creates this view over the old state, so a load the
          // destroyed view dropped is requested again for every language in the doc.
          const inDoc = new Set<string>()
          editorView.state.doc.descendants((node) => {
            const lang =
              node.type.name === CODE_BLOCK
                ? highlightLanguage(node.attrs.language as string | null)
                : null
            if (lang) inDoc.add(lang)
            return !node.isTextblock
          })
          pending.clear()
          request(inDoc)
          return {
            update: drain,
            destroy: () => {
              destroyed = true
            },
          }
        },
      }),
    ]
  },
})
