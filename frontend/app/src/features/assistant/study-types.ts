/**
 * The study-type tiles under the new-chat composer, mirroring the agent's
 * registry (`src/agent/study_types.py`): the seven knowledge topics by their
 * card slug plus the two non-topic intents, bringing a network of the user's
 * own and the PyPSA playground (the one tile that is a mode: the session
 * opens with the playground skill active). The icons live only here, the ids
 * are what the session carries.
 */
import {
  Activity,
  BatteryCharging,
  ChartColumnStacked,
  Grid2x2,
  Handshake,
  Network,
  Scale,
  SquareDashed,
  UtilityPole,
  type LucideIcon,
} from "lucide-react"

/** The playground tile's id, also the skill it opens the session in. */
export const PLAYGROUND = "playground"

export interface StudyType {
  id: string
  label: string
  icon: LucideIcon
}

export const STUDY_TYPES: readonly StudyType[] = [
  { id: "capacity-expansion", label: "Capacity expansion", icon: ChartColumnStacked },
  { id: "transmission-planning", label: "Transmission planning", icon: UtilityPole },
  { id: "storage-dispatch", label: "Storage dispatch", icon: BatteryCharging },
  { id: "clean-procurement", label: "Clean procurement", icon: Handshake },
  { id: "locational-electricity-markets", label: "Locational electricity markets", icon: Grid2x2 },
  { id: "marginal-price-prediction", label: "Marginal price prediction", icon: Activity },
  { id: "asset-cost-benefit", label: "Asset cost-benefit", icon: Scale },
  { id: "import-network", label: "Import own network", icon: Network },
  { id: PLAYGROUND, label: "PyPSA playground", icon: SquareDashed },
]

/** The tile for an id, undefined for none or one this build does not know. */
export const studyType = (id: string | null | undefined): StudyType | undefined =>
  id ? STUDY_TYPES.find((t) => t.id === id) : undefined
