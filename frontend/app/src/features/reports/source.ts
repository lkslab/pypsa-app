/**
 * One block as one markdown fence, and back.
 *
 * Storage is unchanged — the server keeps blocks as JSON. This is a projection for
 * editing a chart or a metric as the text that defines it: `serializeFence` when the
 * block flips open, `parseFence` on every keystroke. Both are pure, which is where
 * the correctness of the feature lives (source.test.ts).
 *
 * A fence is ```chart or ```kpi around `key: value` lines. Parsing is strict — an
 * unknown key, an unknown statistic, broken parameters JSON all give null, and the
 * caller keeps the block it already had. A typo costs the edit, never the block.
 */
import type { ChartBlock, KpiBlock, StatisticName, VizType } from "./blocks"
import { statisticLabel, STATISTICS, VIZ_TYPES } from "./blocks"

// ---------- Serialize ----------

/** A block as its fence. Defaults are left out, so the text stays the short version. */
export function serializeFence(block: ChartBlock | KpiBlock): string {
  const lines = [`statistic: ${block.statistic}`]
  if (block.type === "chart") {
    lines.push(`viz: ${block.viz}`)
    if (block.title) lines.push(`title: ${block.title}`)
  } else {
    lines.push(`agg: ${block.agg}`)
    if (block.title !== statisticLabel(block.statistic)) lines.push(`title: ${block.title}`)
    if (block.unit) lines.push(`unit: ${block.unit}`)
  }
  if (block.width !== undefined && block.width !== 1) lines.push(`width: ${block.width}`)
  const parameters = block.parameters ?? {}
  if (Object.keys(parameters).length) lines.push(`parameters: ${JSON.stringify(parameters)}`)
  return ["```" + block.type, ...lines, "```"].join("\n")
}

// ---------- Parse ----------

const FENCE_OPEN = /^```(chart|kpi)$/
const FIELD = /^([a-z_]+):[ \t]*(.*)$/

const CHART_KEYS = new Set(["statistic", "viz", "width", "title", "parameters"])
const KPI_KEYS = new Set(["statistic", "title", "unit", "agg", "width", "parameters"])
const AGGS: KpiBlock["agg"][] = ["sum", "mean", "max", "min"]

/** A fence body as fields, or null if anything about it is off. Strict on purpose. */
function fields(body: string[], allowed: Set<string>): Record<string, string> | null {
  const out: Record<string, string> = {}
  for (const raw of body) {
    const line = raw.trim()
    if (!line) continue
    const match = FIELD.exec(line)
    if (!match || !allowed.has(match[1]) || match[1] in out) return null
    out[match[1]] = match[2].trim()
  }
  return out
}

function parameters(raw: string | undefined): Record<string, unknown> | null {
  if (raw === undefined) return {}
  try {
    const value: unknown = JSON.parse(raw)
    if (!value || typeof value !== "object" || Array.isArray(value)) return null
    return value as Record<string, unknown>
  } catch {
    return null
  }
}

/** Fence body to block, or null if it does not describe one. */
function parseFenceBody(kind: "chart" | "kpi", body: string[]): ChartBlock | KpiBlock | null {
  const found = fields(body, kind === "chart" ? CHART_KEYS : KPI_KEYS)
  if (!found) return null

  const statistic = found.statistic as StatisticName
  if (!STATISTICS.includes(statistic)) return null
  const params = parameters(found.parameters)
  if (!params) return null
  // A fraction of the column, so an absent width is the whole of it.
  const width = found.width === undefined ? 1 : Number(found.width)
  if (!Number.isFinite(width) || width <= 0 || width > 1) return null

  if (kind === "chart") {
    const viz = (found.viz ?? "bar") as VizType
    if (!VIZ_TYPES.includes(viz)) return null
    return {
      type: "chart",
      id: "",
      title: found.title ?? "",
      statistic,
      viz,
      width,
      parameters: params,
    }
  }

  const agg = (found.agg ?? "sum") as KpiBlock["agg"]
  if (!AGGS.includes(agg)) return null
  return {
    type: "kpi",
    id: "",
    title: found.title ?? statisticLabel(statistic),
    statistic,
    agg,
    unit: found.unit ?? "",
    width,
    parameters: params,
  }
}

/** A whole fence to a block with no id yet — the caller owns identity. */
export function parseFence(text: string): ChartBlock | KpiBlock | null {
  const lines = text.trim().split("\n")
  const open = FENCE_OPEN.exec(lines[0].trim())
  if (!open || lines.length < 2 || lines[lines.length - 1].trim() !== "```") return null
  return parseFenceBody(open[1] as "chart" | "kpi", lines.slice(1, -1))
}
