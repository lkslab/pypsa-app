/**
 * The workspace Figures tab: every chart the app can draw, each under a few
 * plausible production inputs, rendered through the same card the chat uses.
 * Opened by the chat header's Figures button and the command palette; one
 * singleton tab per project, keyed by the store.
 */
import { FigureGalleryPanel } from "./FigureGalleryPanel"
import { useTabEntry } from "@/stores/tab-context"

export default function FiguresTab() {
  const { entry } = useTabEntry()
  if (entry.desc.kind !== "figures") return null
  return <FigureGalleryPanel />
}
