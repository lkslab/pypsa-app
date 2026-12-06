/** The one file that lists the layer types. */
import { capacityMapType } from "./capacity-map"
import type { LayerRegistry } from "./contract"
import { geometryType } from "./geometry"
import { gridType } from "./grid"
import { createRegistry } from "./registry-core"

export { capacityMapType, geometryType, gridType }
export { definitionOf, instanceOfDefinition } from "./chart-query"

export const LAYER_TYPES: LayerRegistry = createRegistry([gridType, geometryType, capacityMapType])
