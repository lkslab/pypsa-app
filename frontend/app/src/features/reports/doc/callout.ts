/**
 * GitHub-style alert blockquotes (`> [!NOTE]` and the other four kinds) map
 * to `calloutNode` and back. The tokenizer runs before marked's own
 * blockquote rule (custom block extensions always get first look), and
 * yields to it - returns `undefined` - for any blockquote that isn't an
 * alert, so plain `>` quotes stay `blockquote` nodes from StarterKit.
 */
import { mergeAttributes, Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"

export const CALLOUT_NAME = "calloutNode"

export const CALLOUT_KINDS = ["note", "tip", "important", "warning", "caution"] as const
export type CalloutKind = (typeof CALLOUT_KINDS)[number]

/** GitHub alert labels, one per kind — the visible text a `.report-callout-label`
 *  line carries above the body, matched to per-kind color in `index.css`. */
const CALLOUT_LABELS: Record<CalloutKind, string> = {
  note: "Note",
  tip: "Tip",
  important: "Important",
  warning: "Warning",
  caution: "Caution",
}

/** ProseMirror's `DOMSerializer` builds a `renderHTML` spec with
 *  `document.createElement`, which always makes an HTML-namespace element —
 *  a bare `"svg"`/`"path"` tag never paints. `"<namespace> <tag>"` is
 *  `prosemirror-model`'s own syntax for a namespaced element (see
 *  `renderSpec`), hence the `SVG_NS` prefix on every tag below. */
const SVG_NS = "http://www.w3.org/2000/svg"

/** Lucide's own path data (`info`, `lightbulb`, `message-square-warning`,
 *  `triangle-alert`, `octagon-alert`), inlined as static DOMOutputSpec nodes
 *  rather than imported as React components — this node view is plain
 *  `renderHTML` + CSS, no React, so there's no icon component to mount. */
const CALLOUT_ICON_PATHS: Record<CalloutKind, [string, Record<string, string>][]> = {
  note: [
    [`${SVG_NS} circle`, { cx: "12", cy: "12", r: "10" }],
    [`${SVG_NS} path`, { d: "M12 16v-4" }],
    [`${SVG_NS} path`, { d: "M12 8h.01" }],
  ],
  tip: [
    [
      `${SVG_NS} path`,
      {
        d: "M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5",
      },
    ],
    [`${SVG_NS} path`, { d: "M9 18h6" }],
    [`${SVG_NS} path`, { d: "M10 22h4" }],
  ],
  important: [
    [
      `${SVG_NS} path`,
      {
        d: "M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z",
      },
    ],
    [`${SVG_NS} path`, { d: "M12 15h.01" }],
    [`${SVG_NS} path`, { d: "M12 7v4" }],
  ],
  warning: [
    [`${SVG_NS} path`, { d: "m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3" }],
    [`${SVG_NS} path`, { d: "M12 9v4" }],
    [`${SVG_NS} path`, { d: "M12 17h.01" }],
  ],
  caution: [
    [`${SVG_NS} path`, { d: "M12 16h.01" }],
    [`${SVG_NS} path`, { d: "M12 8v4" }],
    [
      `${SVG_NS} path`,
      {
        d: "M15.312 2a2 2 0 0 1 1.414.586l4.688 4.688A2 2 0 0 1 22 8.688v6.624a2 2 0 0 1-.586 1.414l-4.688 4.688a2 2 0 0 1-1.414.586H8.688a2 2 0 0 1-1.414-.586l-4.688-4.688A2 2 0 0 1 2 15.312V8.688a2 2 0 0 1 .586-1.414l4.688-4.688A2 2 0 0 1 8.688 2z",
      },
    ],
  ],
}

const CALLOUT_ICON_ATTRS = {
  xmlns: "http://www.w3.org/2000/svg",
  width: "14",
  height: "14",
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  "stroke-width": "2",
  "stroke-linecap": "round",
  "stroke-linejoin": "round",
  "aria-hidden": "true",
}

const MARKER = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/i

const calloutTokenizer: MarkdownTokenizer = {
  name: CALLOUT_NAME,
  level: "block",

  start(src: string) {
    const match = /^>\s?\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/im.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string, _tokens, lexer): MarkdownToken | undefined {
    const lines = src.split("\n")
    const quoteLines: string[] = []
    let index = 0
    while (index < lines.length && lines[index].startsWith(">")) {
      quoteLines.push(lines[index])
      index += 1
    }
    if (quoteLines.length === 0) {
      return undefined
    }

    const stripped = quoteLines.map(line => line.replace(/^>\s?/, ""))
    const marker = MARKER.exec(stripped[0])
    if (!marker) {
      return undefined
    }

    const kind = marker[1].toLowerCase() as CalloutKind
    const body = stripped.slice(1).join("\n")
    const tokens = body.trim() ? lexer.blockTokens(body) : []

    const consumed = quoteLines.length
    let raw = lines.slice(0, consumed).join("\n")
    if (consumed < lines.length) {
      raw += "\n"
    }

    return { type: CALLOUT_NAME, raw, kind, tokens }
  },
}

export const CalloutNode = Node.create({
  name: CALLOUT_NAME,
  group: "block",
  content: "block+",
  defining: true,

  addAttributes() {
    return {
      kind: {
        default: "note",
        parseHTML: element => element.getAttribute("data-kind") ?? "note",
        renderHTML: attributes => ({ "data-kind": attributes.kind as string }),
      },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${CALLOUT_NAME}"]`, contentElement: ".report-callout-body" }]
  },

  // The GitHub-alert look (border, tint, icon-and-label line) is plain DOM +
  // CSS (`.report-callout-*` in `index.css`), not a React node view - there's
  // no interactivity here, just a label/icon that varies by `kind`.
  renderHTML({ node, HTMLAttributes }) {
    const kind = (node.attrs.kind as CalloutKind | undefined) ?? "note"
    return [
      "div",
      mergeAttributes(HTMLAttributes, { "data-type": CALLOUT_NAME }),
      [
        "div",
        { class: "report-callout-label", contenteditable: "false" },
        [`${SVG_NS} svg`, CALLOUT_ICON_ATTRS, ...CALLOUT_ICON_PATHS[kind]],
        ["span", {}, CALLOUT_LABELS[kind]],
      ],
      ["div", { class: "report-callout-body" }, 0],
    ]
  },

  markdownTokenName: CALLOUT_NAME,
  markdownTokenizer: calloutTokenizer,

  parseMarkdown: (token, helpers) => {
    const parseBlockChildren = helpers.parseBlockChildren ?? helpers.parseChildren
    const content = parseBlockChildren(token.tokens ?? [])
    return helpers.createNode(
      CALLOUT_NAME,
      { kind: token.kind ?? "note" },
      content.length ? content : [{ type: "paragraph" }],
    )
  },

  renderMarkdown: (node, h) => {
    const kind = (node.attrs?.kind ?? "note") as string
    const children = node.content ?? []
    const blocks = children.map((child, index) => {
      const rendered = h.renderChild ? h.renderChild(child, index) : h.renderChildren([child])
      return rendered
        .split("\n")
        .map(line => (line.trim() === "" ? ">" : `> ${line}`))
        .join("\n")
    })

    let result = `> [!${kind.toUpperCase()}]`
    blocks.forEach((block, index) => {
      result += index === 0 ? `\n${block}` : `\n>\n${block}`
    })
    return result
  },
})
