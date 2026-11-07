import type { Viewport } from "@/components/map"
import { flag, list, text, type FieldCodec } from "@/workspace/field-codecs"
import { isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"

const inRange = (n: number, lo: number, hi: number) => Number.isFinite(n) && n >= lo && n <= hi

/** The camera as `lng,lat,zoom`, quantized to 3/3/1 decimals so a pan does not churn the URL. */
const cameraCodec: FieldCodec<Viewport | null> = {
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

/** The map section's URL-carried state. `hidden` lists branch layer keys (`component:carrier`). */
export const MAP_FIELDS = [
  { name: "carrier", default: "", history: "push", codec: text },
  { name: "size", default: "", history: "push", codec: text },
  { name: "buscolor", default: "", history: "push", codec: text },
  { name: "width", default: "", history: "push", codec: text },
  { name: "branchcolor", default: "", history: "push", codec: text },
  { name: "buscmap", default: "", history: "push", codec: text },
  { name: "branchcmap", default: "", history: "push", codec: text },
  { name: "flow", default: true, history: "push", codec: flag },
  { name: "pie", default: true, history: "push", codec: flag },
  { name: "split", default: false, history: "push", codec: flag },
  { name: "scale", default: "1", history: "push", codec: text },
  { name: "t", default: "", history: "replace", codec: text },
  { name: "v", default: null, history: "replace", codec: cameraCodec },
  { name: "hidden", default: [] as string[], history: "push", codec: list() },
  { name: "hiddencarriers", default: [] as string[], history: "push", codec: list() },
  { name: "geometry", default: false, history: "push", codec: flag },
] as const satisfies readonly FieldDef[]

/** The map section's store-only state: the picked locations and the picked branch. */
export const MAP_SCRATCH = shape(
  { selection: [] as string[], branch: "" },
  { selection: isStringList, branch: isString },
)
