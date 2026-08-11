/**
 * The whole report as one markdown text, and back. The only file that knows the
 * mapping, so a future move to stored markdown replaces this file and the schema
 * and nothing else.
 *
 * The dialect is closed. Headings open sections, fences are blocks, everything
 * else is prose kept verbatim inside a text block. Unknown syntax is never
 * rejected and never special.
 *
 * `parseDocument(serializeDocument(c), c)` is `c` for anything the parser itself
 * produced. Four shapes the text cannot represent are normalized instead. A text
 * block whose text is blank or padded comes back trimmed, or not at all. Two
 * adjacent text blocks are one prose run, so they come back as one block. A text
 * block is always full width. An untitled leading section with no blocks leaves
 * no text behind to reopen it.
 */
import type { Block, ChartBlock, KpiBlock, ReportContent, Section } from "./blocks"
import { newId } from "./blocks"
import { parseFence, serializeFence } from "./source"

export type DocToken =
  | { kind: "heading"; from: number; to: number; title: string }
  | { kind: "fence"; from: number; to: number; text: string; block: ChartBlock | KpiBlock | null }
  | { kind: "prose"; from: number; to: number; text: string }

const HEADING = /^## (.*)$/
const FENCE_OPEN = /^```(chart|kpi)\s*$/

/** The document as tokens, with character offsets into `text` (CM6 positions). */
export function scanDocument(text: string): DocToken[] {
  const tokens: DocToken[] = []
  const lines = text.split("\n")
  const starts: number[] = []
  let at = 0
  for (const line of lines) {
    starts.push(at)
    at += line.length + 1
  }
  const end = (line: number) => starts[line] + lines[line].length

  // Prose accumulates as a line range, emitted when something else interrupts it.
  let proseFrom = -1
  const flushProse = (stop: number) => {
    if (proseFrom === -1) return
    let a = proseFrom
    let b = stop
    proseFrom = -1
    // Blank edges are separators, interior blanks belong to the run.
    while (a < b && !lines[a].trim()) a++
    while (b > a && !lines[b - 1].trim()) b--
    if (a >= b) return
    tokens.push({ kind: "prose", from: starts[a], to: end(b - 1), text: lines.slice(a, b).join("\n") })
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const heading = HEADING.exec(line)
    if (heading) {
      flushProse(i)
      tokens.push({ kind: "heading", from: starts[i], to: end(i), title: heading[1].trim() })
      continue
    }
    if (FENCE_OPEN.test(line)) {
      let close = -1
      for (let j = i + 1; j < lines.length; j++) {
        if (lines[j].trim() === "```") {
          close = j
          break
        }
      }
      if (close !== -1) {
        flushProse(i)
        const fenceText = lines.slice(i, close + 1).join("\n")
        tokens.push({
          kind: "fence",
          from: starts[i],
          to: end(close),
          text: fenceText,
          block: parseFence(fenceText),
        })
        i = close
        continue
      }
      // No closing fence, so it is prose like anything else unrecognised.
    }
    if (proseFrom === -1) proseFrom = i
  }
  flushProse(lines.length)
  return tokens
}

/** Content as the markdown that defines it, blocks blank-line separated. */
export function serializeDocument(content: ReportContent): string {
  const parts: string[] = []
  for (const section of content.sections ?? []) {
    // Only the leading section may go unheaded. An untitled one further down still
    // needs its bare marker, or reading the text back merges it into its predecessor.
    if (section.title || parts.length) parts.push(`## ${section.title}`)
    for (const block of section.blocks ?? []) {
      if (block.type === "text") {
        const text = (block.text ?? "").trim()
        if (text) parts.push(text)
      } else {
        parts.push(serializeFence(block))
      }
    }
  }
  return parts.length ? parts.join("\n\n") + "\n" : ""
}

interface ParsedSection {
  title: string
  /** Blocks as the text describes them, every id still a placeholder. */
  blocks: Block[]
}

function toSections(tokens: DocToken[]): ParsedSection[] {
  const sections: ParsedSection[] = []
  let current: ParsedSection | null = null
  // Blocks before any heading open an untitled section.
  const open = () => current ?? (current = { title: "", blocks: [] })
  for (const token of tokens) {
    if (token.kind === "heading") {
      if (current) sections.push(current)
      current = { title: token.title, blocks: [] }
    } else if (token.kind === "fence") {
      // A fence that does not parse describes no block, so it carries none.
      if (token.block) open().blocks.push(token.block)
    } else {
      open().blocks.push({ type: "text", id: "", text: token.text, width: 1 })
    }
  }
  if (current) sections.push(current)
  return sections
}

/** Consume-in-order multimap, so duplicate keys pair first-to-first. */
class Pool<T> {
  private map = new Map<string, T[]>()
  add(key: string, value: T) {
    const list = this.map.get(key) ?? []
    list.push(value)
    this.map.set(key, list)
  }
  take(key: string): T | undefined {
    return this.map.get(key)?.shift()
  }
}

/** Identity by content, keyed the same way whichever side the block comes from. */
const blockKey = (block: Block): string =>
  block.type === "text" ? `text ${(block.text ?? "").trim()}` : `${block.type} ${serializeFence(block)}`

/**
 * Exact-content matches anchor first, then what is left pairs by type in
 * document order. Getting this wrong reassigns ids per keystroke and remounts
 * every chart, so it stays a pure function under heavy test.
 */
function reconcileBlocks(parsed: Block[], prevBlocks: Block[]): Block[] {
  const exact = new Pool<Block>()
  for (const block of prevBlocks) exact.add(blockKey(block), block)

  const resolved: (Block | null)[] = parsed.map((p) => {
    const match = exact.take(blockKey(p))
    return match ? ({ ...p, id: match.id } as Block) : null
  })

  const claimed = new Set(resolved.filter((b) => b !== null).map((b) => b.id))
  const leftovers = new Pool<Block>()
  for (const block of prevBlocks) if (!claimed.has(block.id)) leftovers.add(block.type, block)

  return resolved.map((block, i) => {
    if (block) return block
    const fallback = leftovers.take(parsed[i].type)
    return { ...parsed[i], id: fallback?.id ?? newId() } as Block
  })
}

function reconcileSections(parsed: ParsedSection[], prev: ReportContent): Section[] {
  const prevSections = prev.sections ?? []
  const byTitle = new Pool<Section>()
  for (const section of prevSections) byTitle.add(section.title ?? "", section)

  const matched = parsed.map((p) => byTitle.take(p.title))
  const claimed = new Set(matched.filter((s) => s !== undefined).map((s) => s.id))
  const rest = prevSections.filter((s) => !claimed.has(s.id))

  return parsed.map((section, i) => {
    const old = matched[i] ?? rest.shift()
    return {
      id: old?.id ?? newId(),
      title: section.title,
      blocks: reconcileBlocks(section.blocks, old?.blocks ?? []),
    }
  })
}

function parseTokens(tokens: DocToken[], prev: ReportContent): ReportContent {
  return { version: 2, sections: reconcileSections(toSections(tokens), prev) }
}

/** Markdown to content, ids carried over from `prev` wherever a block still matches. */
export function parseDocument(text: string, prev: ReportContent): ReportContent {
  return parseTokens(scanDocument(text), prev)
}

export interface AnnotatedFence {
  from: number
  to: number
  id: string
  block: ChartBlock | KpiBlock
}

/** Fence ranges with the ids parseDocument would assign, for range-by-id lookups. */
export function annotateDocument(text: string, prev: ReportContent): AnnotatedFence[] {
  const tokens = scanDocument(text)
  const ids = (parseTokens(tokens, prev).sections ?? []).flatMap((s) => (s.blocks ?? []).map((b) => b.id))
  const fences: AnnotatedFence[] = []
  // Block order follows token order, so one cursor walks both.
  let i = 0
  for (const token of tokens) {
    if (token.kind === "heading") continue
    if (token.kind === "prose") {
      i++
      continue
    }
    if (token.block) fences.push({ from: token.from, to: token.to, id: ids[i++], block: token.block })
  }
  return fences
}
