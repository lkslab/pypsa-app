/**
 * The map feature: the project Map tab's explorer kind, the stage, the "Open on map" dialog and the
 * input-layer scene converter. This barrel exports the kind, `AddToMap`, `OpenOnMap` and `MapActions`.
 * The stage, the dialog and the scene stay out of it so maplibre
 * stays out of the eager chunks.
 */
export { MAP_KIND, type MapDescriptor } from "./kind"
export { AddToMap } from "./AddToMap"
export { OpenOnMap } from "./OpenOnMap"
export { MapActions } from "./MapActions"
