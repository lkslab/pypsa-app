/**
 * The workspace tab for one document an assistant session read beyond its
 * files: a knowledge base card, a policy registry answer, or the instruction
 * text its turns are prompted with. Read-only text, opened from the session's
 * Context tab, headed by the file the content came from in its repository so
 * the reader knows where to look, or what to change. The document is fetched
 * as the reader, never as the agent, so looking never fetches the knowledge
 * base or leaves a trace in the session.
 */
import { ErrorState } from "@/components/list-rows"
import { DetailSkeleton } from "@/components/skeletons"
import { TextLines } from "@/components/text-lines"
import { useAgentKnowledgeDocument } from "@/lib/api/queries"
import { useTabEntry } from "@/stores/tab-context"
import { INSTRUCTIONS_PATH } from "./context"

const CAPTIONS = {
  instructions: "sent on every turn",
  knowledge: "knowledge base",
  policy: "policy registry",
  tools: "tool definition",
} as const

export default function KnowledgeTab() {
  const { entry } = useTabEntry()
  const desc = entry.desc
  const sessionId = desc.kind === "knowledge" ? desc.sessionId : undefined
  const path = desc.kind === "knowledge" ? desc.path : ""
  const query = desc.kind === "knowledge" ? desc.query : undefined
  const { data, isLoading, error, refetch } = useAgentKnowledgeDocument(sessionId, path, query)
  if (desc.kind !== "knowledge") return null

  const shown = query ? `${path}?${decodeURIComponent(query)}` : path
  const name = path === INSTRUCTIONS_PATH ? "Instructions" : shown
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-border px-3">
        <span className="min-w-0 flex-1 truncate font-mono text-xs" title={data ? `${name} (${data.source})` : name}>
          {name}
          {data && <span className="text-muted-foreground"> ({data.source})</span>}
        </span>
        <span className="shrink-0 text-2xs text-muted-foreground">
          {data ? CAPTIONS[data.kind] : path === INSTRUCTIONS_PATH ? CAPTIONS.instructions : ""}
        </span>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {isLoading ? (
          <DetailSkeleton />
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} className="p-4" />
        ) : data ? (
          <TextLines text={data.content} />
        ) : null}
      </div>
    </div>
  )
}
