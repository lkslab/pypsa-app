/**
 * markerImageId/parseMarkerImageId are a round trip: maplibre reports a missing
 * image by id and the resolver has to rebuild the marker from that id alone. It
 * reports *every* missing id, ours or not, so decoding has to reject strangers.
 */
import { describe, expect, it } from "vitest"
import { MARKER_SHAPES } from "@/lib/registry/components"
import { markerImageId, parseMarkerImageId } from "./markers"

describe("marker image ids", () => {
  it("round trips every shape", () => {
    for (const shape of MARKER_SHAPES) {
      expect(parseMarkerImageId(markerImageId(shape, "#ff0055"))).toEqual({
        shape,
        color: "#ff0055",
      })
    }
  })

  it("ignores an id that is not ours", () => {
    expect(parseMarkerImageId("some-sprite")).toBeNull()
    expect(parseMarkerImageId("cluster|circle|#fff")).toBeNull()
  })

  it("rejects a shape this build does not know instead of drawing a blank marker", () => {
    expect(parseMarkerImageId("marker|hexagon|#fff")).toBeNull()
  })

  it("rejects a malformed id", () => {
    expect(parseMarkerImageId("marker|circle")).toBeNull()
    expect(parseMarkerImageId("marker|circle|")).toBeNull()
    expect(parseMarkerImageId("")).toBeNull()
  })
})
