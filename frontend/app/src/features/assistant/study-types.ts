/**
 * The study-type tiles under the new-chat composer, mirroring the agent's
 * registry (`backend/agent/study_types.py`): the fourteen knowledge topics by
 * their card slug plus the two non-topic intents, bringing a network of the
 * user's own and the PyPSA playground. A tile is a way of asking, not a mode:
 * picking one seeds a short open opener into the composer, the reader finishes
 * and sends, and the assistant scopes from those words exactly as it would from
 * typed ones (offering the study, loading the playground itself). The icons
 * (#355's two-tone set) and the seeds live only here; nothing of the tile
 * reaches the session.
 */
import {
  AssetCostBenefitIcon,
  CapacityExpansionIcon,
  CarbonManagementIcon,
  CleanProcurementIcon,
  EFuelsIcon,
  HydrogenGridIcon,
  ImportNetworkIcon,
  IndustrialDecarbonisationIcon,
  LocationalMarketsIcon,
  MarginalPriceIcon,
  MunicipalHeatIcon,
  PlaygroundIcon,
  SecurityOfSupplyIcon,
  StorageDispatchIcon,
  TransmissionPlanningIcon,
  TransportElectrificationIcon,
  type StudyTypeIcon,
} from "./study-type-icons"

/** The playground tile's id. */
export const PLAYGROUND = "playground"

export interface StudyType {
  id: string
  label: string
  icon: StudyTypeIcon
  /** The opener the tile puts in the composer ("Regarding …"), left for the reader to finish. */
  seed: string
}

export const STUDY_TYPES: readonly StudyType[] = [
  {
    id: "capacity-expansion",
    label: "Capacity expansion",
    icon: CapacityExpansionIcon,
    seed: "Regarding capacity expansion…",
  },
  {
    id: "transmission-planning",
    label: "Transmission planning",
    icon: TransmissionPlanningIcon,
    seed: "Regarding transmission planning…",
  },
  {
    id: "storage-dispatch",
    label: "Storage dispatch",
    icon: StorageDispatchIcon,
    seed: "Regarding storage dispatch…",
  },
  {
    id: "clean-procurement",
    label: "Clean procurement",
    icon: CleanProcurementIcon,
    seed: "Regarding clean procurement…",
  },
  {
    id: "locational-electricity-markets",
    label: "Locational electricity markets",
    icon: LocationalMarketsIcon,
    seed: "Regarding locational electricity markets…",
  },
  {
    id: "marginal-price-prediction",
    label: "Marginal price prediction",
    icon: MarginalPriceIcon,
    seed: "Regarding electricity prices…",
  },
  {
    id: "asset-cost-benefit",
    label: "Asset cost-benefit",
    icon: AssetCostBenefitIcon,
    seed: "Regarding the costs and benefits of an asset…",
  },
  {
    id: "hydrogen-grid",
    label: "Hydrogen grid",
    icon: HydrogenGridIcon,
    seed: "Regarding a hydrogen grid…",
  },
  {
    id: "municipal-heat",
    label: "Municipal heat",
    icon: MunicipalHeatIcon,
    seed: "Regarding municipal heat…",
  },
  {
    id: "industrial-decarbonisation",
    label: "Industrial decarbonisation",
    icon: IndustrialDecarbonisationIcon,
    seed: "Regarding industry decarbonisation…",
  },
  {
    id: "e-fuels",
    label: "E-fuels",
    icon: EFuelsIcon,
    seed: "Regarding e-fuels…",
  },
  {
    id: "carbon-management",
    label: "Carbon management",
    icon: CarbonManagementIcon,
    seed: "Regarding carbon management…",
  },
  {
    id: "transport-electrification",
    label: "Transport electrification",
    icon: TransportElectrificationIcon,
    seed: "Regarding transport electrification…",
  },
  {
    id: "security-of-supply",
    label: "Security of supply",
    icon: SecurityOfSupplyIcon,
    seed: "Regarding security of supply…",
  },
  {
    id: "import-network",
    label: "Import own network",
    icon: ImportNetworkIcon,
    seed: "Regarding a network of my own…",
  },
  {
    id: PLAYGROUND,
    label: "PyPSA playground",
    icon: PlaygroundIcon,
    seed: "Regarding a PyPSA concept…",
  },
]

/** The tile for an id, undefined for none or one this build does not know. */
export const studyType = (id: string | null | undefined): StudyType | undefined =>
  id ? STUDY_TYPES.find((t) => t.id === id) : undefined
