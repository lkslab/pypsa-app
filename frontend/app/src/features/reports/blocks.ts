/**
 * The block vocabulary, straight off the generated schema so the frontend has no
 * second opinion about what a report contains. Everything here is data: the
 * renderer (Block.tsx) and the editor (BlockDialog.tsx) both read from it.
 */
import type { Schemas } from "@/lib/api/client"
import { humanize } from "@/lib/format"

export type ChartBlock = Schemas["ChartBlock"]
export type KpiBlock = Schemas["KpiBlock"]
export type TextBlock = Schemas["TextBlock"]
export type Block = ChartBlock | KpiBlock | TextBlock
export type Section = Schemas["Section"]
export type ReportContent = Schemas["ReportContent"]
export type ReportResponse = Schemas["ReportResponse"]
export type StatisticName = ChartBlock["statistic"]
export type VizType = ChartBlock["viz"]
export type BlockWidth = ChartBlock["width"]

/**
 * Every statistic the API accepts, for the picker. Keyed rather than listed so a
 * statistic the schema gains and this misses is a compile error, not a gap in the
 * menu. Order follows the schema union.
 */
const STATISTIC_SET: Record<StatisticName, null> = {
  capacity_factor: null,
  capex: null,
  curtailment: null,
  energy_balance: null,
  expanded_capacity: null,
  expanded_capex: null,
  fom: null,
  installed_capacity: null,
  installed_capex: null,
  market_value: null,
  opex: null,
  optimal_capacity: null,
  overnight_cost: null,
  prices: null,
  revenue: null,
  supply: null,
  system_cost: null,
  transmission: null,
  withdrawal: null,
}

export const STATISTICS = Object.keys(STATISTIC_SET) as StatisticName[]

/**
 * Which renderer draws a viz. The user picks a statistic and a shape; that this
 * splits into "we chart it from the numbers" and "the server draws it" is an
 * implementation detail and never a control in the UI.
 */
export const VIZ_ENGINE: Record<VizType, "echarts" | "plotly"> = {
  bar: "echarts",
  line: "echarts",
  area: "echarts",
  scatter: "plotly",
  box: "plotly",
  violin: "plotly",
  histogram: "plotly",
  map: "plotly",
}

export const VIZ_TYPES = Object.keys(VIZ_ENGINE) as VizType[]

export const statisticLabel = humanize

export const blockTitle = (block: ChartBlock | KpiBlock): string =>
  block.title || statisticLabel(block.statistic)

export const newId = () => Math.random().toString(36).slice(2, 10)

/**
 * The identity of a statistics request: two blocks asking the same thing share a
 * cache entry and one slot in a batch, however they differ in how they draw it.
 */
export const specKey = (block: ChartBlock | KpiBlock): string =>
  `${block.statistic}|${JSON.stringify(block.parameters ?? {})}`

export function newSection(title = "New section"): Section {
  return { id: newId(), title, blocks: [] }
}

export function newChartBlock(partial: Partial<ChartBlock> = {}): ChartBlock {
  return {
    type: "chart",
    id: newId(),
    title: "",
    statistic: "installed_capacity",
    viz: "bar",
    parameters: { groupby: ["carrier"], nice_names: true },
    width: 0.5,
    ...partial,
  }
}

export function newKpiBlock(partial: Partial<KpiBlock> = {}): KpiBlock {
  return {
    type: "kpi",
    id: newId(),
    title: "New metric",
    statistic: "system_cost",
    parameters: {},
    agg: "sum",
    unit: "",
    width: 0.33,
    ...partial,
  }
}

export function newTextBlock(text = ""): TextBlock {
  return { type: "text", id: newId(), text, width: 1 }
}

// ---------- Inserting ----------

/** Put a block in a section, after `afterBlockId` when given and present, else last. */
export function insertBlock(
  content: ReportContent,
  sectionId: string,
  block: Block,
  afterBlockId?: string,
): ReportContent {
  return {
    ...content,
    sections: (content.sections ?? []).map((section) => {
      if (section.id !== sectionId) return section
      const blocks = section.blocks ?? []
      const at = afterBlockId ? blocks.findIndex((b) => b.id === afterBlockId) : -1
      return {
        ...section,
        blocks: at === -1 ? [...blocks, block] : [...blocks.slice(0, at + 1), block, ...blocks.slice(at + 1)],
      }
    }),
  }
}

/** Same, for sections. */
export function insertSection(
  content: ReportContent,
  section: Section,
  afterSectionId?: string,
): ReportContent {
  const sections = content.sections ?? []
  const at = afterSectionId ? sections.findIndex((s) => s.id === afterSectionId) : -1
  return {
    ...content,
    sections:
      at === -1 ? [...sections, section] : [...sections.slice(0, at + 1), section, ...sections.slice(at + 1)],
  }
}

// ---------- Reordering ----------
//
// Both moves are a splice on the draft. They live here, away from the drag
// library, because the only thing worth checking is the index arithmetic: the
// insertion point shifts when an item is removed from ahead of it.

const clamp = (index: number, length: number) => Math.max(0, Math.min(index, length))

/** Move a block within or between sections. `index` is the slot before removal. */
export function moveBlock(
  content: ReportContent,
  src: { sectionId: string; blockId: string },
  dst: { sectionId: string; index: number },
): ReportContent {
  const sections = content.sections ?? []
  const from = sections.find((s) => s.id === src.sectionId)
  const block = from?.blocks?.find((b) => b.id === src.blockId)
  if (!from || !block) return content

  const sameSection = src.sectionId === dst.sectionId
  const fromIndex = from.blocks?.findIndex((b) => b.id === src.blockId) ?? -1
  let at = dst.index
  if (sameSection && fromIndex < at) at -= 1

  return {
    ...content,
    sections: sections.map((section) => {
      if (section.id !== src.sectionId && section.id !== dst.sectionId) return section
      let blocks = section.blocks ?? []
      if (section.id === src.sectionId) blocks = blocks.filter((b) => b.id !== src.blockId)
      if (section.id === dst.sectionId) {
        const target = clamp(at, blocks.length)
        blocks = [...blocks.slice(0, target), block, ...blocks.slice(target)]
      }
      return { ...section, blocks }
    }),
  }
}

/** Move a section. `index` is the slot before removal, as with blocks. */
export function moveSection(content: ReportContent, sectionId: string, index: number): ReportContent {
  const sections = content.sections ?? []
  const fromIndex = sections.findIndex((s) => s.id === sectionId)
  if (fromIndex === -1) return content

  const without = sections.filter((s) => s.id !== sectionId)
  const at = clamp(fromIndex < index ? index - 1 : index, without.length)
  return {
    ...content,
    sections: [...without.slice(0, at), sections[fromIndex], ...without.slice(at)],
  }
}

/**
 * The starting document, for the one case the server cannot supply it: a
 * deployment that refuses the create (the read-only demo). Mirrors
 * services/report.py — if they drift, the demo is the one that looks wrong.
 */
export function defaultContent(): ReportContent {
  const chart = (statistic: StatisticName, title: string) =>
    newChartBlock({ statistic, title, viz: "bar", width: 0.5 })

  return {
    version: 2,
    sections: [
      {
        id: newId(),
        title: "Headlines",
        blocks: [
          newKpiBlock({ title: "Optimal Capacity", statistic: "optimal_capacity", unit: "MW" }),
          newKpiBlock({ title: "System Cost", statistic: "system_cost", unit: "EUR" }),
          newKpiBlock({ title: "Curtailment", statistic: "curtailment", unit: "MWh" }),
        ],
      },
      {
        id: newId(),
        title: "Capacity",
        blocks: [
          chart("optimal_capacity", "Optimal capacity by carrier"),
          chart("installed_capacity", "Installed capacity by carrier"),
        ],
      },
      {
        id: newId(),
        title: "Dispatch",
        blocks: [
          newChartBlock({
            statistic: "energy_balance",
            title: "Energy balance over time",
            viz: "area",
            width: 1,
            parameters: { groupby: ["carrier"], aggregate_time: false, nice_names: true },
          }),
        ],
      },
      {
        id: newId(),
        title: "Costs",
        blocks: [
          chart("capex", "Capital expenditure by carrier"),
          chart("opex", "Operational expenditure by carrier"),
        ],
      },
    ],
  }
}
