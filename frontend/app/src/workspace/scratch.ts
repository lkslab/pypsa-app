import { isRecord } from "@/lib/persisted"
import type { ScratchDef } from "./types"

export const isString = (v: unknown): v is string => typeof v === "string"
export const isBoolean = (v: unknown): v is boolean => typeof v === "boolean"
export const isStringList = (v: unknown): v is string[] => Array.isArray(v) && v.every(isString)

/** A guard for a string-literal union. */
export const isOneOf =
  <const V extends readonly string[]>(values: V) =>
  (v: unknown): v is V[number] =>
    typeof v === "string" && values.includes(v)

/**
 * A scratch declaration from its initial value and one guard per key. A parsed
 * record gets missing keys from `initial`; a non-record or a present key that
 * fails its guard rejects the whole slot.
 */
export function shape<T extends Record<string, unknown>>(
  initial: T,
  guards: { [K in keyof T]: (v: unknown) => v is T[K] },
): ScratchDef<T> {
  return {
    initial,
    parse(raw) {
      if (!isRecord(raw)) return null
      const out: Record<string, unknown> = {}
      for (const key of Object.keys(initial)) {
        if (!Object.hasOwn(raw, key) || raw[key] === undefined) {
          out[key] = initial[key]
        } else if (guards[key](raw[key])) {
          out[key] = raw[key]
        } else {
          return null
        }
      }
      return out as T
    },
  }
}
