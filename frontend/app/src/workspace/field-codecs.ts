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
