import type { Viewport } from "@/components/map"

/** Maps a URL field's string form to its value type, with method syntax so `FieldCodec<T>` stays assignable to `FieldCodec<unknown>`. */
export interface FieldCodec<T> {
  /** The value, or null when the raw string is not one this codec produces. */
  parse(raw: string): T | null
  format(value: T): string
}

export const text: FieldCodec<string> = {
  parse: (raw) => raw,
  format: (value) => value,
}

/** A flag codec accepting only `1` and `0`. */
export const flag: FieldCodec<boolean> = {
  parse: (raw) => (raw === "1" ? true : raw === "0" ? false : null),
  format: (value) => (value ? "1" : "0"),
}

/** A string-literal enum: only the listed members parse. */
export function oneOf<const V extends readonly string[]>(values: V): FieldCodec<V[number]> {
  return {
    parse: (raw) => values.find((v) => v === raw) ?? null,
    format: (value) => value,
  }
}

/** An ordered set of strings, comma-joined with each member percent-encoded so a member may contain a comma. */
export function list(): FieldCodec<string[]> {
  const dedupe = (members: string[]) => [...new Set(members.filter((m) => m !== ""))]
  return {
    parse: (raw) => {
      try {
        return dedupe(raw.split(",").map(decodeURIComponent))
      } catch {
        return null
      }
    },
    format: (value) => dedupe(value).map(encodeURIComponent).join(","),
  }
}

const inRange = (n: number, lo: number, hi: number) => Number.isFinite(n) && n >= lo && n <= hi

/** The camera as `lng,lat,zoom`, quantized to 3/3/1 decimals so a pan does not churn the URL. */
export const camera: FieldCodec<Viewport | null> = {
  parse: (raw) => {
    const parts = raw.split(",")
    if (parts.length !== 3) return null
    const [lng, lat, zoom] = parts.map(Number)
    if (!inRange(lng, -180, 180) || !inRange(lat, -90, 90) || !inRange(zoom, 0, 24)) return null
    return { center: [lng, lat], zoom }
  },
  format: (value) =>
    value
      ? `${value.center[0].toFixed(3)},${value.center[1].toFixed(3)},${value.zoom.toFixed(1)}`
      : "",
}

/** Weights in 0..1 as `id:0.50,id:0.25`, each id percent-encoded; a value outside the range refuses the whole string. */
export const weights: FieldCodec<Record<string, number>> = {
  parse: (raw) => {
    const out: Record<string, number> = {}
    if (raw === "") return out
    for (const pair of raw.split(",")) {
      const at = pair.lastIndexOf(":")
      if (at < 0) return null
      const num = pair.slice(at + 1)
      const value = num.trim() === "" ? NaN : Number(num)
      if (!inRange(value, 0, 1)) return null
      try {
        out[decodeURIComponent(pair.slice(0, at))] = value
      } catch {
        return null
      }
    }
    return out
  },
  format: (value) =>
    Object.entries(value)
      .map(([id, v]) => `${encodeURIComponent(id)}:${v.toFixed(2)}`)
      .join(","),
}
