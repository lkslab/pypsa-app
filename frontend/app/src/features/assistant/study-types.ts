/**
 * The study-type tiles under the new-chat composer, mirroring the agent's
 * registry (`backend/agent/study_types.py`): the fourteen knowledge topics by
 * their card slug plus the two non-topic intents, bringing a network of the
 * user's own and the PyPSA playground. A tile is a way of asking, not a mode:
 * picking one seeds its sentence into the composer, the reader edits and
 * sends, and the assistant scopes from those words exactly as it would from
 * typed ones (offering the study, loading the playground itself). The icons
 * and the seeds live only here; nothing of the tile reaches the session. The
 * seven sector and security tiles carry lucide placeholders until the two-tone
 * set of #355 lands.
 */
import {
  Activity,
  BatteryCharging,
  Car,
  ChartColumnStacked,
  Cloud,
  Factory,
  Flame,
  Grid2x2,
  Handshake,
  Network,
  Scale,
  ShieldCheck,
  Ship,
  SquareDashed,
  UtilityPole,
  Waypoints,
  type LucideIcon,
} from "lucide-react"

/** The playground tile's id. */
export const PLAYGROUND = "playground"

export interface StudyType {
  id: string
  label: string
  icon: LucideIcon
  /** The sentence the tile puts in the composer, in the reader's own voice. */
  seed: string
}

export const STUDY_TYPES: readonly StudyType[] = [
  {
    id: "capacity-expansion",
    label: "Capacity expansion",
    icon: ChartColumnStacked,
    seed: "I want to plan the generation and storage mix for a country or region.",
  },
  {
    id: "transmission-planning",
    label: "Transmission planning",
    icon: UtilityPole,
    seed: "I want to look at which grid lines are worth building or reinforcing.",
  },
  {
    id: "storage-dispatch",
    label: "Storage dispatch",
    icon: BatteryCharging,
    seed: "I want to understand how storage would be used and what it earns.",
  },
  {
    id: "clean-procurement",
    label: "Clean procurement",
    icon: Handshake,
    seed: "I want to look at clean power procurement for a site, such as a data centre.",
  },
  {
    id: "locational-electricity-markets",
    label: "Locational electricity markets",
    icon: Grid2x2,
    seed: "I want to see how prices would differ by location under a zonal or nodal market.",
  },
  {
    id: "marginal-price-prediction",
    label: "Marginal price prediction",
    icon: Activity,
    seed: "I want to see what electricity prices a future system would produce.",
  },
  {
    id: "asset-cost-benefit",
    label: "Asset cost-benefit",
    icon: Scale,
    seed: "I want to weigh the costs and benefits of one asset, such as a plant or a line.",
  },
  {
    id: "hydrogen-grid",
    label: "Hydrogen grid",
    icon: Waypoints,
    seed: "I want to look at a hydrogen network: where it is produced, stored and used.",
  },
  {
    id: "municipal-heat",
    label: "Municipal heat",
    icon: Flame,
    seed: "I want to plan how a town or region decarbonises its heating.",
  },
  {
    id: "industrial-decarbonisation",
    label: "Industrial decarbonisation",
    icon: Factory,
    seed: "I want to look at how an industry switches its fuels and processes.",
  },
  {
    id: "e-fuels",
    label: "E-fuels",
    icon: Ship,
    seed: "I want to look at producing synthetic fuels, for shipping or aviation.",
  },
  {
    id: "carbon-management",
    label: "Carbon management",
    icon: Cloud,
    seed: "I want to look at capturing, transporting and storing or using CO2.",
  },
  {
    id: "transport-electrification",
    label: "Transport electrification",
    icon: Car,
    seed: "I want to see what electrifying transport does to the power system.",
  },
  {
    id: "security-of-supply",
    label: "Security of supply",
    icon: ShieldCheck,
    seed: "I want to test how well the system holds up in a bad year or an outage.",
  },
  {
    id: "import-network",
    label: "Import own network",
    icon: Network,
    seed: "I want to bring in a network of my own and look at it here.",
  },
  {
    id: PLAYGROUND,
    label: "PyPSA playground",
    icon: SquareDashed,
    seed: "Explain a concept to me on a small toy model.",
  },
]

/** The tile for an id, undefined for none or one this build does not know. */
export const studyType = (id: string | null | undefined): StudyType | undefined =>
  id ? STUDY_TYPES.find((t) => t.id === id) : undefined
