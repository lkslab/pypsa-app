/**
 * The study-type tiles under the new-chat composer, mirroring the agent's
 * registry (`backend/agent/study_types.py`): the fourteen knowledge topics by
 * their card slug plus the two non-topic intents, bringing a network of the
 * user's own and the PyPSA playground. A tile is a way of asking, not a mode:
 * picking one marks it under the composer and names it on the session the
 * first send creates (`study_type`, recorded and nothing more); the reader
 * types their own words, and the assistant scopes from those exactly as it
 * would without a tile. The icons (#355's two-tone set) live only here.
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
}

export const STUDY_TYPES: readonly StudyType[] = [
  {
    id: "capacity-expansion",
    label: "Capacity expansion",
    icon: CapacityExpansionIcon,
  },
  {
    id: "transmission-planning",
    label: "Transmission planning",
    icon: TransmissionPlanningIcon,
  },
  {
    id: "storage-dispatch",
    label: "Storage dispatch",
    icon: StorageDispatchIcon,
  },
  {
    id: "clean-procurement",
    label: "Clean procurement",
    icon: CleanProcurementIcon,
  },
  {
    id: "locational-electricity-markets",
    label: "Locational electricity markets",
    icon: LocationalMarketsIcon,
  },
  {
    id: "marginal-price-prediction",
    label: "Marginal price prediction",
    icon: MarginalPriceIcon,
  },
  {
    id: "asset-cost-benefit",
    label: "Asset cost-benefit",
    icon: AssetCostBenefitIcon,
  },
  {
    id: "hydrogen-grid",
    label: "Hydrogen grid",
    icon: HydrogenGridIcon,
  },
  {
    id: "municipal-heat",
    label: "Municipal heat",
    icon: MunicipalHeatIcon,
  },
  {
    id: "industrial-decarbonisation",
    label: "Industrial decarbonisation",
    icon: IndustrialDecarbonisationIcon,
  },
  {
    id: "e-fuels",
    label: "E-fuels",
    icon: EFuelsIcon,
  },
  {
    id: "carbon-management",
    label: "Carbon management",
    icon: CarbonManagementIcon,
  },
  {
    id: "transport-electrification",
    label: "Transport electrification",
    icon: TransportElectrificationIcon,
  },
  {
    id: "security-of-supply",
    label: "Security of supply",
    icon: SecurityOfSupplyIcon,
  },
  {
    id: "import-network",
    label: "Import own network",
    icon: ImportNetworkIcon,
  },
  {
    id: PLAYGROUND,
    label: "PyPSA playground",
    icon: PlaygroundIcon,
  },
]
