/**
 * The workspace Figure ranking tab: the figure ranker's decisions in one
 * assistant session, plotted. Opened by the chat header's Figure ranking
 * button; one tab per session, keyed by the store.
 */
import { FigureRankingPanel } from "./FigureRankingPanel"
import { useTabEntry } from "@/stores/tab-context"

export default function FigureRankingTab() {
  const { entry } = useTabEntry()
  if (entry.desc.kind !== "ranking") return null
  return <FigureRankingPanel sessionId={entry.desc.sessionId} />
}
