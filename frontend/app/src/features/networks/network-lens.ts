import { Map, Table } from "lucide-react"
import type { LensOption } from "@/components/shell/LensToggle"

export type NetworkView = "map" | "tables"

export const NETWORK_LENSES: LensOption<NetworkView>[] = [
  { id: "map", label: "Map", icon: Map },
  { id: "tables", label: "Tables", icon: Table },
]

/** Any value that is not "tables" reads as the map lens, including one from a stale link. */
export const asView = (raw: string): NetworkView => (raw === "tables" ? "tables" : "map")
