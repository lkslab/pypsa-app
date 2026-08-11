import {
  Battery,
  Circle,
  Database,
  Globe,
  Hexagon,
  Link2,
  Network,
  Omega,
  Scale,
  Spline,
  Tag,
  Zap,
  type LucideIcon,
} from "lucide-react"
import { ArrowDownToLine, RefreshCw } from "lucide-react"
import { formatNumber } from "@/lib/format"

export const MARKER_SHAPES = ["circle", "triangle-up", "triangle-down", "square", "diamond"] as const
export type MarkerShape = (typeof MARKER_SHAPES)[number]

export const isMarkerShape = (v: unknown): v is MarkerShape =>
  MARKER_SHAPES.includes(v as MarkerShape)

export interface ComponentSpec {
  name: string
  label: string
  icon: LucideIcon
  markerShape: MarkerShape | null
  /** For branch components: which columns reference the endpoint buses. */
  edge?: { from: string; to: string }
  /** For injector components: which column references the bus. */
  busRef?: string
  /** Presentation grouping of columns for tables/inspector. Ungrouped columns land in "Other". */
  fieldGroups: Record<string, string[]>
  /** Columns shown in map popovers and compact summaries. */
  keyFields: string[]
  /** Per-column value formatters. */
  format?: Record<string, (v: unknown) => string>
}

const num = (v: unknown) => formatNumber(v)

export const COMPONENT_REGISTRY: Record<string, ComponentSpec> = {
  Bus: {
    name: "Bus",
    label: "Buses",
    icon: Circle,
    markerShape: "circle",
    fieldGroups: {
      Identity: ["carrier", "type", "unit"],
      Position: ["x", "y", "location"],
      Electrical: ["v_nom", "v_mag_pu_set", "v_mag_pu_min", "v_mag_pu_max", "control"],
    },
    keyFields: ["carrier", "v_nom", "x", "y"],
    format: { v_nom: num, x: num, y: num },
  },
  Carrier: {
    name: "Carrier",
    label: "Carriers",
    icon: Tag,
    markerShape: null,
    fieldGroups: {
      Identity: ["nice_name", "color"],
      Emissions: ["co2_emissions", "max_growth", "max_relative_growth"],
    },
    keyFields: ["nice_name", "color", "co2_emissions"],
  },
  Generator: {
    name: "Generator",
    label: "Generators",
    icon: Zap,
    markerShape: "triangle-up",
    busRef: "bus",
    fieldGroups: {
      Identity: ["bus", "carrier", "type", "control"],
      Capacity: ["p_nom", "p_nom_opt", "p_nom_extendable", "p_nom_min", "p_nom_max", "e_sum_min", "e_sum_max"],
      Dispatch: ["p_set", "q_set", "p_min_pu", "p_max_pu", "sign", "efficiency", "committable"],
      Costs: ["capital_cost", "marginal_cost", "marginal_cost_quadratic", "start_up_cost", "shut_down_cost", "stand_by_cost"],
      Commitment: ["min_up_time", "min_down_time", "up_time_before", "down_time_before", "ramp_limit_up", "ramp_limit_down", "ramp_limit_start_up", "ramp_limit_shut_down"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus", "carrier", "p_nom", "p_nom_opt", "marginal_cost"],
    format: { p_nom: num, p_nom_opt: num, capital_cost: num, marginal_cost: num, efficiency: num },
  },
  Load: {
    name: "Load",
    label: "Loads",
    icon: ArrowDownToLine,
    markerShape: "triangle-down",
    busRef: "bus",
    fieldGroups: {
      Identity: ["bus", "carrier", "type"],
      Dispatch: ["p_set", "q_set", "sign"],
    },
    keyFields: ["bus", "carrier", "p_set"],
    format: { p_set: num, q_set: num },
  },
  Line: {
    name: "Line",
    label: "Lines",
    icon: Spline,
    markerShape: null,
    edge: { from: "bus0", to: "bus1" },
    fieldGroups: {
      Identity: ["bus0", "bus1", "carrier", "type"],
      Electrical: ["x", "r", "g", "b", "v_ang_min", "v_ang_max", "v_nom"],
      Capacity: ["s_nom", "s_nom_opt", "s_nom_extendable", "s_nom_min", "s_nom_max", "s_max_pu", "num_parallel"],
      Costs: ["capital_cost"],
      Geometry: ["length", "terrain_factor"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus0", "bus1", "s_nom", "s_nom_opt", "length"],
    format: { s_nom: num, s_nom_opt: num, length: num, x: num, r: num },
  },
  Link: {
    name: "Link",
    label: "Links",
    icon: Link2,
    markerShape: null,
    edge: { from: "bus0", to: "bus1" },
    fieldGroups: {
      Identity: ["bus0", "bus1", "carrier", "type"],
      Capacity: ["p_nom", "p_nom_opt", "p_nom_extendable", "p_nom_min", "p_nom_max", "p_min_pu", "p_max_pu"],
      Dispatch: ["p_set", "efficiency", "committable"],
      Costs: ["capital_cost", "marginal_cost", "stand_by_cost"],
      Geometry: ["length", "terrain_factor"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus0", "bus1", "p_nom", "p_nom_opt", "efficiency"],
    format: { p_nom: num, p_nom_opt: num, efficiency: num, length: num },
  },
  Transformer: {
    name: "Transformer",
    label: "Transformers",
    icon: RefreshCw,
    markerShape: null,
    edge: { from: "bus0", to: "bus1" },
    fieldGroups: {
      Identity: ["bus0", "bus1", "type", "model"],
      Electrical: ["x", "r", "g", "b", "tap_ratio", "tap_side", "tap_position", "phase_shift"],
      Capacity: ["s_nom", "s_nom_opt", "s_nom_extendable", "s_nom_min", "s_nom_max", "s_max_pu", "num_parallel"],
      Costs: ["capital_cost"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus0", "bus1", "s_nom", "tap_ratio"],
    format: { s_nom: num, tap_ratio: num },
  },
  StorageUnit: {
    name: "StorageUnit",
    label: "Storage Units",
    icon: Battery,
    markerShape: "square",
    busRef: "bus",
    fieldGroups: {
      Identity: ["bus", "carrier", "type", "control"],
      Capacity: ["p_nom", "p_nom_opt", "p_nom_extendable", "p_nom_min", "p_nom_max", "max_hours"],
      State: ["state_of_charge_initial", "state_of_charge_initial_per_period", "cyclic_state_of_charge", "cyclic_state_of_charge_per_period"],
      Dispatch: ["p_set", "q_set", "p_min_pu", "p_max_pu", "sign", "efficiency_store", "efficiency_dispatch", "standing_loss", "inflow", "spill_cost"],
      Costs: ["capital_cost", "marginal_cost", "marginal_cost_storage"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus", "carrier", "p_nom", "max_hours"],
    format: { p_nom: num, max_hours: num },
  },
  Store: {
    name: "Store",
    label: "Stores",
    icon: Database,
    markerShape: "square",
    busRef: "bus",
    fieldGroups: {
      Identity: ["bus", "carrier", "type"],
      Capacity: ["e_nom", "e_nom_opt", "e_nom_extendable", "e_nom_min", "e_nom_max", "e_min_pu", "e_max_pu"],
      State: ["e_initial", "e_initial_per_period", "e_cyclic", "e_cyclic_per_period"],
      Dispatch: ["p_set", "q_set", "sign", "standing_loss"],
      Costs: ["capital_cost", "marginal_cost", "marginal_cost_storage"],
      Build: ["build_year", "lifetime"],
    },
    keyFields: ["bus", "carrier", "e_nom", "e_nom_opt"],
    format: { e_nom: num, e_nom_opt: num },
  },
  ShuntImpedance: {
    name: "ShuntImpedance",
    label: "Shunt Impedances",
    icon: Omega,
    markerShape: "diamond",
    busRef: "bus",
    fieldGroups: {
      Identity: ["bus", "carrier"],
      Electrical: ["g", "b"],
    },
    keyFields: ["bus", "g", "b"],
  },
  GlobalConstraint: {
    name: "GlobalConstraint",
    label: "Global Constraints",
    icon: Scale,
    markerShape: null,
    fieldGroups: {
      Definition: ["type", "carrier_attribute", "sense", "constant", "investment_period"],
      Result: ["mu"],
    },
    keyFields: ["type", "sense", "constant"],
  },
  Shape: {
    name: "Shape",
    label: "Shapes",
    icon: Hexagon,
    markerShape: null,
    fieldGroups: {
      Identity: ["component", "idx", "type"],
    },
    keyFields: ["component", "idx", "type"],
  },
  SubNetwork: {
    name: "SubNetwork",
    label: "Sub-Networks",
    icon: Network,
    markerShape: null,
    fieldGroups: {
      Identity: ["carrier", "slack_bus"],
    },
    keyFields: ["carrier", "slack_bus"],
  },
}

/** Spec for a component name, with a generic fallback for unknown types. */
export function getComponentSpec(name: string): ComponentSpec {
  const known = COMPONENT_REGISTRY[name]
  if (known) return known
  return {
    name,
    label: name,
    icon: Globe,
    markerShape: null,
    fieldGroups: {},
    keyFields: [],
  }
}

/**
 * The schema types `components_count` as an open bag of `unknown`, so the
 * coercion happens once here instead of every consumer asserting
 * `Record<string, number>` and then not trusting it. Absent counts stay
 * `undefined` — "not loaded yet" is not the same answer as "no components".
 */
export function componentCounts(
  raw: Record<string, unknown> | null | undefined,
): Record<string, number> | undefined {
  if (!raw) return undefined
  return Object.fromEntries(Object.entries(raw).map(([name, n]) => [name, Number(n) || 0]))
}

/** Split the present columns into the spec's field groups, ungrouped ones into "Other". */
export function groupFields(spec: ComponentSpec, columns: string[]): [string, string[]][] {
  const groups: [string, string[]][] = []
  const used = new Set<string>()
  for (const [group, fields] of Object.entries(spec.fieldGroups)) {
    const present = fields.filter((f) => columns.includes(f))
    present.forEach((f) => used.add(f))
    if (present.length) groups.push([group, present])
  }
  const rest = columns.filter((c) => !used.has(c))
  if (rest.length) groups.push(["Other", rest])
  return groups
}

/** Order components: registry order first, unknown types appended alphabetically. */
export function orderComponents(names: string[]): string[] {
  const known = Object.keys(COMPONENT_REGISTRY)
  return [...names].sort((a, b) => {
    const ia = known.indexOf(a)
    const ib = known.indexOf(b)
    if (ia === -1 && ib === -1) return a.localeCompare(b)
    if (ia === -1) return 1
    if (ib === -1) return -1
    return ia - ib
  })
}
