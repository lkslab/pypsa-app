/** The selection stage's URL-carried half, which branch layers and carriers are hidden, read before the glyph stage. */
import { useCallback, useMemo } from "react"
import { useTabField } from "@/workspace"
import { toggle } from "./selection"

export interface MapVisibility {
  /** Hidden line layer keys, `${component}:${carrier ?? ""}`. */
  hidden: ReadonlySet<string>
  hiddenCarriers: ReadonlySet<string>
  toggleHiddenLayer(key: string): void
  toggleHiddenCarrier(carrier: string): void
}

export function useVisibility(): MapVisibility {
  const [hiddenList, setHiddenList] = useTabField("hidden")
  const [hiddenCarrierList, setHiddenCarrierList] = useTabField("hiddencarriers")
  const hidden = useMemo(() => new Set(hiddenList), [hiddenList])
  const hiddenCarriers = useMemo(() => new Set(hiddenCarrierList), [hiddenCarrierList])
  const toggleHiddenLayer = useCallback(
    (key: string) => setHiddenList([...toggle(hidden, key)]),
    [hidden, setHiddenList],
  )
  const toggleHiddenCarrier = useCallback(
    (carrier: string) => setHiddenCarrierList([...toggle(hiddenCarriers, carrier)]),
    [hiddenCarriers, setHiddenCarrierList],
  )
  return { hidden, hiddenCarriers, toggleHiddenLayer, toggleHiddenCarrier }
}
