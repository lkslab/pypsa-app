/** The payloads a map can draw: a grid or a geometry, and the guard that tells them from the rest. */
import type { ChartPayload, PayloadOf } from "./compilers/types"

export type InputPayload = PayloadOf<"grid"> | PayloadOf<"geometry">

export const isInputPayload = (p: ChartPayload): p is InputPayload =>
  p.data.kind === "grid" || p.data.kind === "geometry"
