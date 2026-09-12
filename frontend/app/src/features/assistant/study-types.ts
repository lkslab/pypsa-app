import {
  Activity,
  BarChart3,
  BatteryCharging,
  LineChart,
  type LucideIcon,
  Map,
  Scale,
  Shapes,
  Waypoints,
} from "lucide-react"

/** One study the assistant can help scope, as the landing presents it. */
export interface StudyType {
  id: string
  label: string
  description: string
  /** Prefilled into the composer when the row is picked; the user still sends. */
  prompt: string
  icon: LucideIcon
}

/**
 * The study types the landing offers, a curated presentation set. The first
 * four align with existing knowledge topic cards, but this list is not wired to
 * the knowledge base: picking a row only prefills the composer.
 */
export const STUDY_TYPES: StudyType[] = [
  {
    id: "asset-cost-benefit",
    label: "Asset cost-benefit",
    description: "Weigh an asset's cost against the value it delivers.",
    prompt: "Help me run an asset cost-benefit analysis for my network.",
    icon: Scale,
  },
  {
    id: "capacity-expansion",
    label: "Capacity expansion",
    description: "Find the least-cost mix of generation and storage to build.",
    prompt: "Plan a least-cost capacity expansion for my network.",
    icon: BarChart3,
  },
  {
    id: "marginal-price-prediction",
    label: "Marginal price prediction",
    description: "Estimate how marginal electricity prices evolve over time.",
    prompt: "Predict the marginal electricity prices in my network.",
    icon: LineChart,
  },
  {
    id: "locational-electricity-markets",
    label: "Locational electricity markets",
    description: "Compare prices and congestion across nodes and zones.",
    prompt: "Analyse the locational electricity markets across my network's nodes.",
    icon: Map,
  },
  {
    id: "storage-dispatch",
    label: "Storage dispatch",
    description: "See how batteries and storage charge and discharge over time.",
    prompt: "Examine the storage dispatch behaviour in my network.",
    icon: BatteryCharging,
  },
  {
    id: "transmission-planning",
    label: "Transmission planning",
    description: "Test where new lines relieve congestion best.",
    prompt: "Help me plan transmission reinforcements for my network.",
    icon: Waypoints,
  },
  {
    id: "demand-forecasting",
    label: "Demand forecasting",
    description: "Project future electricity demand and its drivers.",
    prompt: "Forecast the electricity demand for my network.",
    icon: Activity,
  },
  {
    id: "miscellaneous",
    label: "Miscellaneous",
    description: "Explore something else about your networks.",
    prompt: "Help me explore my networks.",
    icon: Shapes,
  },
]
