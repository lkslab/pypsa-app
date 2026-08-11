import { describe, expect, it } from "vitest"
import type { Block, ReportContent } from "./blocks"
import { STATISTICS, VIZ_TYPES, statisticLabel } from "./blocks"
import { annotateDocument, parseDocument, scanDocument, serializeDocument } from "./document"

const content = (): ReportContent => ({
  version: 2,
  sections: [
    {
      id: "hero",
      title: "Headlines",
      blocks: [
        {
          type: "kpi",
          id: "k1",
          title: "Cost",
          statistic: "system_cost",
          agg: "sum",
          unit: "EUR",
          width: 0.33,
          parameters: {},
        },
      ],
    },
    {
      id: "s1",
      title: "Capacity",
      blocks: [
        { type: "text", id: "t1", text: "Coal is out by 2035.", width: 1 },
        { type: "chart", id: "b1", title: "", statistic: "capex", viz: "bar", width: 0.5, parameters: {} },
        { type: "chart", id: "b2", title: "", statistic: "opex", viz: "bar", width: 0.5, parameters: {} },
      ],
    },
  ],
})

describe("serializeDocument", () => {
  it("emits headings, prose and fences in order, blank-line separated", () => {
    const text = serializeDocument(content())
    expect(text).toBe(
      [
        "## Headlines",
        "",
        "```kpi\nstatistic: system_cost\nagg: sum\ntitle: Cost\nunit: EUR\nwidth: 0.33\n```",
        "",
        "## Capacity",
        "",
        "Coal is out by 2035.",
        "",
        "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
        "",
        "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```",
        "",
      ].join("\n"),
    )
  })

  it("an untitled leading section emits no heading line", () => {
    const text = serializeDocument({
      version: 2,
      sections: [{ id: "s0", title: "", blocks: [{ type: "text", id: "t", text: "Preamble.", width: 1 }] }],
    })
    expect(text.startsWith("Preamble.")).toBe(true)
  })

  it("an empty report is an empty document", () => {
    expect(serializeDocument({ version: 2, sections: [] })).toBe("")
  })

  it("an untitled section below the first keeps its boundary through a round trip", () => {
    const original: ReportContent = {
      version: 2,
      sections: [
        { id: "s0", title: "Intro", blocks: [{ type: "text", id: "t1", text: "First.", width: 1 }] },
        { id: "s1", title: "", blocks: [{ type: "text", id: "t2", text: "Second.", width: 1 }] },
      ],
    }
    const parsed = parseDocument(serializeDocument(original), original)
    expect(parsed).toEqual(original)
  })
})

describe("scanDocument", () => {
  it("tokenizes headings, fences and prose with correct offsets", () => {
    const text = "## A\n\nProse line.\n\n```chart\nstatistic: capex\nviz: bar\n```\n"
    const tokens = scanDocument(text)
    expect(tokens.map((t) => t.kind)).toEqual(["heading", "prose", "fence"])
    const [h, p, f] = tokens
    expect(text.slice(h.from, h.to)).toBe("## A")
    expect(text.slice(p.from, p.to)).toBe("Prose line.")
    expect(f.kind === "fence" && f.block?.statistic).toBe("capex")
  })

  it("an unterminated fence is prose", () => {
    const tokens = scanDocument("```chart\nstatistic: capex\n")
    expect(tokens.map((t) => t.kind)).toEqual(["prose"])
  })

  it("a fence that does not parse still tokenizes as a fence with a null block", () => {
    const tokens = scanDocument("```chart\nstatistic: nonsense\n```\n")
    expect(tokens).toHaveLength(1)
    expect(tokens[0].kind === "fence" && tokens[0].block).toBeNull()
  })

  it("prose keeps interior blank lines as one token", () => {
    const tokens = scanDocument("One.\n\nTwo.\n")
    expect(tokens).toHaveLength(1)
    expect(tokens[0].kind === "prose" && tokens[0].text).toBe("One.\n\nTwo.")
  })

  it("an empty or blank document has no tokens", () => {
    expect(scanDocument("")).toEqual([])
    expect(scanDocument("\n\n  \n")).toEqual([])
  })

  it("spans a fence that opens the document and ends without a trailing newline", () => {
    const text = "```chart\nstatistic: capex\nviz: bar\n```"
    const [f] = scanDocument(text)
    expect([f.from, f.to]).toEqual([0, text.length])
    expect(f.kind === "fence" && f.block?.statistic).toBe("capex")
  })

  it("spans prose that ends without a trailing newline", () => {
    const [p] = scanDocument("Hi")
    expect([p.from, p.to]).toEqual([0, 2])
  })
})

describe("parseDocument", () => {
  it("round-trips its own serialization, ids aside", () => {
    const original = content()
    const parsed = parseDocument(serializeDocument(original), original)
    const strip = (c: ReportContent) =>
      c.sections?.map((s) => ({
        title: s.title,
        blocks: s.blocks?.map(({ id: _id, ...rest }) => rest),
      }))
    expect(strip(parsed)).toEqual(strip(original))
  })

  it("content before the first heading becomes an untitled section", () => {
    const parsed = parseDocument("Preamble.\n\n## A\n", content())
    expect(parsed.sections?.[0]?.title).toBe("")
    expect(parsed.sections?.[0]?.blocks?.[0]).toMatchObject({ type: "text", text: "Preamble." })
    expect(parsed.sections?.[1]?.title).toBe("A")
  })

  it("an unparseable fence drops out of the parsed document", () => {
    const parsed = parseDocument("## A\n\n```chart\nstatistic: nonsense\n```\n", content())
    expect(parsed.sections?.[0]?.blocks).toEqual([])
  })

  it("unknown syntax folds into prose verbatim", () => {
    const parsed = parseDocument("## A\n\n> quoted\n| cell |\n", content())
    expect(parsed.sections?.[0]?.blocks?.[0]).toMatchObject({ text: "> quoted\n| cell |" })
  })

  it("a heading-only document yields an empty section", () => {
    const parsed = parseDocument("## Alone\n", content())
    expect(parsed.sections).toEqual([expect.objectContaining({ title: "Alone", blocks: [] })])
  })

  it("an empty document has no sections", () => {
    expect(parseDocument("", content())).toEqual({ version: 2, sections: [] })
  })
})

/**
 * The round trip over generated documents. Only shapes the dialect can represent
 * are generated, which is document.ts's list of normalizations read as a contract.
 * No blank or padded prose, no two text blocks in a row, no untitled leading
 * section without blocks, and every text block a full-width one.
 */
describe("round-trip property", () => {
  // Seeded so a failure is reproducible from the seed the message prints. mulberry32,
  // because a plain LCG leaves consecutive seeds correlated enough that a hundred of
  // them generate one shape.
  const prng = (seed: number) => () => {
    seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32
  }

  const WORDS = ["Coal", "wind", "solar", "grid rebuild", "storage", "2035"]
  const WIDTHS = [0.25, 0.33, 0.5, 1]
  const AGGS = ["sum", "mean", "max", "min"] as const

  function randomContent(rand: () => number): ReportContent {
    const pick = <T,>(list: readonly T[]): T => list[Math.floor(rand() * list.length)]
    const many = <T,>(n: number, fn: () => T) => Array.from({ length: n }, fn)
    let n = 0
    const id = () => `g${++n}`

    const prose = () =>
      many(1 + Math.floor(rand() * 3), () => many(1 + Math.floor(rand() * 4), () => pick(WORDS)).join(" ")).join(
        "\n\n",
      )

    const block = (kind: "chart" | "kpi" | "text"): Block => {
      const statistic = pick(STATISTICS)
      if (kind === "text") return { type: "text", id: id(), text: prose(), width: 1 }
      if (kind === "chart") {
        return {
          type: "chart",
          id: id(),
          title: rand() < 0.5 ? "" : pick(WORDS),
          statistic,
          viz: pick(VIZ_TYPES),
          width: pick(WIDTHS),
          parameters: {},
        }
      }
      return {
        type: "kpi",
        id: id(),
        title: rand() < 0.5 ? statisticLabel(statistic) : pick(WORDS),
        statistic,
        agg: pick(AGGS),
        unit: rand() < 0.5 ? "" : "EUR",
        width: pick(WIDTHS),
        parameters: {},
      }
    }

    const sections = many(1 + Math.floor(rand() * 3), () => ({ id: id(), title: rand() < 0.3 ? "" : pick(WORDS) }))
    return {
      version: 2,
      sections: sections.map((section, i) => {
        const kinds: ("chart" | "kpi" | "text")[] = []
        // An untitled leading section is only reopenable by what it holds.
        const min = i === 0 && !section.title ? 1 : 0
        for (let k = min + Math.floor(rand() * (5 - min)); k > 0; k--) {
          const kind = pick(["chart", "kpi", "text"] as const)
          // Adjacent text blocks are one prose run, so the dialect reads them as one.
          if (kind === "text" && kinds.at(-1) === "text") continue
          kinds.push(kind)
        }
        return { ...section, blocks: kinds.map(block) }
      }),
    }
  }

  it("parse(serialize(c), c) is c, and serialize is idempotent over it", () => {
    const stats = { sections: 0, untitledNonLeading: 0, empty: 0, text: 0, chart: 0, kpi: 0 }
    for (let seed = 1; seed <= 100; seed++) {
      const original = randomContent(prng(seed))
      original.sections!.forEach((s, i) => {
        stats.sections++
        if (i > 0 && !s.title) stats.untitledNonLeading++
        if (!s.blocks!.length) stats.empty++
        for (const b of s.blocks!) stats[b.type]++
      })
      const text = serializeDocument(original)
      const parsed = parseDocument(text, original)
      expect(parsed, `seed ${seed}\n${text}`).toEqual(original)
      expect(serializeDocument(parsed), `seed ${seed}`).toBe(text)
    }
    // A generator that has quietly collapsed into one shape proves nothing, so the
    // corners the round trip needs are asserted as well.
    expect(stats.sections).toBeGreaterThan(150)
    expect(Math.min(stats.untitledNonLeading, stats.empty, stats.text, stats.chart, stats.kpi)).toBeGreaterThan(0)
  })
})

describe("id reconciliation", () => {
  const doc = () => serializeDocument(content())

  it("an untouched document keeps every id", () => {
    const parsed = parseDocument(doc(), content())
    expect(parsed).toEqual(content())
  })

  it("typing inside a fence keeps its id", () => {
    const edited = doc().replace("statistic: capex", "statistic: revenue")
    const parsed = parseDocument(edited, content())
    const blocks = parsed.sections![1].blocks!
    expect(blocks[1]).toMatchObject({ id: "b1", statistic: "revenue" })
    expect(blocks[2].id).toBe("b2")
  })

  it("reordering two fences keeps ids with their text", () => {
    const capex = "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```"
    const opex = "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```"
    const swapped = doc().replace(capex, "@@").replace(opex, capex).replace("@@", opex)
    const blocks = parseDocument(swapped, content()).sections![1].blocks!
    expect(blocks[1]).toMatchObject({ id: "b2", statistic: "opex" })
    expect(blocks[2]).toMatchObject({ id: "b1", statistic: "capex" })
  })

  it("editing prose keeps the text block's id", () => {
    const parsed = parseDocument(doc().replace("2035", "2040"), content())
    expect(parsed.sections![1].blocks![0]).toMatchObject({ id: "t1", text: "Coal is out by 2040." })
  })

  it("a deleted and differently retyped fence mints a new id", () => {
    const edited = doc().replace(
      "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
      "```kpi\nstatistic: capex\nagg: sum\n```",
    )
    const blocks = parseDocument(edited, content()).sections![1].blocks!
    expect(blocks[1].type).toBe("kpi")
    expect(["b1", "b2", "t1", "k1"]).not.toContain(blocks[1].id)
  })

  it("renaming a section keeps its id by position", () => {
    const parsed = parseDocument(doc().replace("## Capacity", "## Kapazität"), content())
    expect(parsed.sections![1]).toMatchObject({ id: "s1", title: "Kapazität" })
  })
})

describe("annotateDocument", () => {
  it("maps ids to fence ranges", () => {
    const text = serializeDocument(content())
    const fences = annotateDocument(text, content())
    expect(fences.map((f) => f.id)).toEqual(["k1", "b1", "b2"])
    const b1 = fences[1]
    expect(text.slice(b1.from, b1.to)).toContain("statistic: capex")
  })

  it("an unparseable fence consumes no id, so later fences keep theirs", () => {
    const opex = "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```"
    const text = serializeDocument(content()).replace(opex, `\`\`\`chart\nstatistic: nonsense\n\`\`\`\n\n${opex}`)
    const fences = annotateDocument(text, content())
    expect(fences.map((f) => f.id)).toEqual(["k1", "b1", "b2"])
    expect(text.slice(fences[2].from, fences[2].to)).toContain("statistic: opex")
    const blocks = parseDocument(text, content()).sections![1].blocks!
    expect(blocks.map((b) => b.id)).toEqual(["t1", "b1", "b2"])
  })
})
