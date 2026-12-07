import { z } from "zod"

export type LayerSource =
  | { kind: "file"; path: string; hash?: string }
  | { kind: "network"; path: string; hash?: string }

export const fileSource = z.strictObject({
  kind: z.literal("file"),
  path: z.string(),
  hash: z.string().optional(),
})

export const networkSource = z.strictObject({
  kind: z.literal("network"),
  path: z.string(),
  hash: z.string().optional(),
})

export const anySource = z.union([fileSource, networkSource])
