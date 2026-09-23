/**
 * The map lens' snapshot axis and scrub position: the axis fetched once for
 * a network, the `t` URL field it round-trips through, and the `live`
 * selection that follows a fresh commit while free to scrub ahead of it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useMapSnapshots } from "@/lib/api/queries"
import { useTabField } from "@/stores/tab-context"
import {
  ALL,
  axisOf,
  bucketStarts,
  formatSelection,
  parseSelection,
  requestFor,
  type Axis,
  type TimeSelection,
} from "./time"

export interface MapTime {
  axis: Axis | null
  live: TimeSelection
  setLive(s: TimeSelection): void
  onCommit(s: TimeSelection): void
  request: ReturnType<typeof requestFor>
  current: number | undefined
  error: unknown
}

export function useMapTime(networkId: string, timeVarying: boolean): MapTime {
  const snapshots = useMapSnapshots(networkId, timeVarying)
  const axis = useMemo(() => (snapshots.data ? axisOf(snapshots.data) : null), [snapshots.data])

  const [t, setT] = useTabField("t", "")
  // `committed` is the selection `t` encodes - ALL for an empty, unparsable
  // or (before the axis loads) unresolvable field. `live` tracks it while
  // scrubbing, following it whenever it changes (a fresh `t`, a new axis)
  // rather than only on mount.
  const committed = useMemo(() => (axis ? parseSelection(t, axis) : ALL), [t, axis])
  const [live, setLive] = useState<TimeSelection>(committed)
  useEffect(() => {
    setLive({ step: committed.step, index: committed.index })
  }, [committed.step, committed.index])

  // A `networkId` change after mount clears `t` and resets `live` directly -
  // when `t` was already "" on both networks, `committed` stays ALL on both
  // and the effect above never fires, so a stale `live` (mid-scrub or
  // mid-play) would otherwise survive the switch. The component keys
  // TimeStrip on `networkId` for the same reason: its own `playing` state
  // must not keep ticking onto the new axis.
  const prevNetworkId = useRef(networkId)
  useEffect(() => {
    if (prevNetworkId.current === networkId) return
    prevNetworkId.current = networkId
    setT("")
    setLive(ALL)
  }, [networkId, setT])

  const request = axis ? requestFor(live, axis) : { step: "all" as const, window: null }

  // The bucket currently scrubbed to, in axis units - shared across every
  // payload's own `frameIndex` lookup, since they all fetch at the same
  // step/window and therefore share one grid of bucket starts.
  const starts = useMemo(() => (axis ? bucketStarts(axis, live.step) : []), [axis, live.step])
  const current = starts[live.index]

  const onCommit = useCallback(
    (s: TimeSelection) => {
      if (!axis) return
      setLive(s)
      setT(formatSelection(s, axis))
    },
    [axis, setT],
  )

  return { axis, live, setLive, onCommit, request, current, error: snapshots.error }
}
