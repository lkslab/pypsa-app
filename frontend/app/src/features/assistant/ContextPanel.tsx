/**
 * The context view of an assistant session: everything its agent has read or
 * written, derived from the tool calls in its messages, each opening read-only
 * in the editor. The instructions every turn is prompted with come first and
 * are always there; then the knowledge documents (cards, policy answers), the
 * workdir files and the session's own artifacts, apart since they open through
 * different routes. The list grows as turns complete; a turn in flight is not
 * yet in it. The Context tab is its home.
 */
import { useMemo } from "react"
import { BookOpen, FileCode2, FilePen, FileText, ScrollText } from "lucide-react"
import { Empty as PanelEmpty, ErrorState, Row } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { useAgentMessages } from "@/lib/api/queries"
import { useOpenInProject } from "@/lib/open"
import { INSTRUCTIONS_PATH, knowledgeTitle, sessionContext, type ContextFile } from "./context"

function accessLabel(file: ContextFile): string {
  const parts: string[] = []
  if (file.reads) parts.push(`read ×${file.reads}`)
  if (file.writes) parts.push(`written ×${file.writes}`)
  return parts.join(", ")
}

/** A knowledge row shows its query in plain text: `targets?year=2030`. */
function shownPath(file: ContextFile): string {
  return file.kind === "knowledge" && file.query ? `${file.path}?${decodeURIComponent(file.query)}` : file.path
}

function rowIcon(file: ContextFile) {
  if (file.kind === "knowledge") return <BookOpen className="size-3.5 shrink-0 text-muted-foreground" />
  if (file.writes) return <FilePen className="size-3.5 shrink-0 text-warning" />
  return <FileText className="size-3.5 shrink-0 text-muted-foreground" />
}

function FileGroup({
  title,
  files,
  onOpen,
}: {
  title: string
  files: ContextFile[]
  onOpen: (file: ContextFile) => void
}) {
  if (files.length === 0) return null
  return (
    <div className="flex flex-col">
      <div className="px-3 pt-3 pb-1 text-2xs font-medium tracking-wide text-muted-foreground uppercase">
        {title} ({files.length})
      </div>
      {files.map((file) => (
        <Row
          key={`${file.kind}:${shownPath(file)}`}
          icon={rowIcon(file)}
          label={<span className="font-mono text-xs">{shownPath(file)}</span>}
          subtitle={accessLabel(file)}
          title={`Open ${shownPath(file)}`}
          onClick={() => onOpen(file)}
        />
      ))}
    </div>
  )
}

export function ContextPanel({ sessionId, projectId }: { sessionId: string; projectId: string }) {
  const { data: messages, isLoading, error, refetch } = useAgentMessages(sessionId)
  const open = useOpenInProject(projectId)
  const context = useMemo(() => sessionContext(messages ?? []), [messages])
  const knowledge = context.files.filter((f) => f.kind === "knowledge")
  const workdir = context.files.filter((f) => f.kind === "workdir")
  const artifacts = context.files.filter((f) => f.kind === "artifact")

  const openFile = (file: ContextFile) =>
    open(
      file.kind === "knowledge"
        ? { kind: "knowledge", sessionId, path: file.path, ...(file.query ? { query: file.query } : {}) }
        : file.kind === "artifact"
          ? { kind: "file", path: file.path, sessionId }
          : { kind: "file", path: file.path },
    )

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        {isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : error ? (
          <ErrorState error={error} onRetry={() => void refetch()} className="p-3" />
        ) : (
          <>
            <div className="flex flex-col">
              <div className="px-3 pt-3 pb-1 text-2xs font-medium tracking-wide text-muted-foreground uppercase">
                Instructions
              </div>
              <Row
                icon={<ScrollText className="size-3.5 shrink-0 text-muted-foreground" />}
                label={<span className="text-xs">{knowledgeTitle(INSTRUCTIONS_PATH)}</span>}
                subtitle="sent on every turn"
                title="Open the instructions"
                onClick={() => open({ kind: "knowledge", sessionId, path: INSTRUCTIONS_PATH })}
              />
            </div>
            {context.files.length === 0 ? (
              <PanelEmpty>
                <FileCode2 className="mb-2 size-5" />
                No files read or written yet.
              </PanelEmpty>
            ) : (
              <>
                <FileGroup title="Knowledge" files={knowledge} onOpen={openFile} />
                <FileGroup title="Project files" files={workdir} onOpen={openFile} />
                <FileGroup title="Session artifacts" files={artifacts} onOpen={openFile} />
              </>
            )}
          </>
        )}
        {context.opaqueCalls > 0 && (
          <p className="px-3 py-3 text-2xs text-muted-foreground">
            {context.opaqueCalls} shell, Python or snakemake {context.opaqueCalls === 1 ? "call" : "calls"} ran as well.
            Files those read are not listed.
          </p>
        )}
      </div>
    </div>
  )
}
