import { z } from "zod"
import type { LayerInstance, LayerRegistry, LayerType } from "./contract"

// oxlint-disable-next-line typescript/no-explicit-any
export function createRegistry(types: LayerType<any, any>[]): LayerRegistry {
  const byId = new Map<string, LayerType<unknown, unknown>>()
  for (const type of types) {
    if (byId.has(type.id)) throw new Error(`Duplicate layer type "${type.id}"`)
    byId.set(type.id, type)
  }

  const branches = types.map((type) =>
    z.strictObject({
      id: z.string(),
      type: z.literal(type.id),
      source: type.source,
      params: type.params,
      visible: z.boolean(),
      opacity: z.number().min(0).max(1).optional(),
    }),
  )
  if (branches.length === 0) throw new Error("A layer registry needs at least one type")
  const instanceSchema = z.discriminatedUnion(
    "type",
    branches as [(typeof branches)[number], ...(typeof branches)[number][]],
  ) as unknown as z.ZodType<LayerInstance>

  const get = (type: string) => {
    const found = byId.get(type)
    if (!found) throw new Error(`Unknown layer type "${type}"`)
    return found
  }

  return {
    get,
    defaults: (type) => get(type).params.parse({}),
    parse: (raw) => instanceSchema.parse(raw),
    instanceSchema,
    jsonSchema: () => z.toJSONSchema(instanceSchema, { io: "input" }),
  }
}
